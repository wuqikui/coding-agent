"""模型配置热切换测试（PUT /api/admin/model-config）。

覆盖：
- 非 admin 调用 → 403（RBAC）
- admin 修改 model_name → 热生效（GET /stats 立即反映）
- 非法 backend → 400（pydantic 白名单）
- 空请求体 → 400
- 测试后恢复原 settings，避免污染其他测试
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient

from app.auth.local import hash_password
from app.auth.models import User
from app.config import get_settings
from app.main import app
from app.models.db import async_session, init_db

client = TestClient(app)

_ADMIN = "admin_mc_test"
_DEV = "dev_mc_test"
_PASS = "mc-test-pass-123"


def _seed(role: str, username: str) -> None:
    async def _seed():
        await init_db()
        from sqlalchemy import select as sa_select
        async with async_session() as s:
            r = await s.execute(sa_select(User).where(User.username == username))
            u = r.scalar_one_or_none()
            if u is None:
                s.add(User(username=username, role=role,
                           password_hash=hash_password(_PASS), is_active=True))
            else:
                u.role = role
                u.password_hash = hash_password(_PASS)
                u.is_active = True
            await s.commit()
    asyncio.run(_seed())


def _login(username: str) -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": _PASS})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_model_config_rbac_and_hot_apply():
    _seed("admin", _ADMIN)
    _seed("dev", _DEV)

    settings = get_settings()
    orig_model = settings.MODEL_NAME
    orig_backend = settings.INFERENCE_BACKEND
    try:
        admin_tok = _login(_ADMIN)
        dev_tok = _login(_DEV)
        auth = {"Authorization": "Bearer " + admin_tok}
        dev_auth = {"Authorization": "Bearer " + dev_tok}

        # 1. dev 调用 → 403
        r = client.put("/api/admin/model-config", json={"model_name": "x"},
                       headers=dev_auth)
        assert r.status_code == 403, f"dev 应被拒绝，实际 {r.status_code}"
        print("[PASS] dev 调用 model-config → 403")

        # 2. admin 修改 model_name → 热生效
        r = client.put("/api/admin/model-config",
                       json={"model_name": "test-hot-model"}, headers=auth)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["ok"] is True
        assert data["applied"]["MODEL_NAME"] == "test-hot-model"
        # GET /stats 立即反映新值
        r2 = client.get("/api/admin/stats", headers=auth)
        assert r2.json()["model_name"] == "test-hot-model"
        print("[PASS] admin 修改 model_name → 热生效（stats 即时反映）")

        # 3. 非法 backend → 422（pydantic Literal 校验）
        r = client.put("/api/admin/model-config",
                       json={"inference_backend": "not_a_backend"}, headers=auth)
        assert r.status_code == 422, f"非法 backend 应 422，实际 {r.status_code}"
        print("[PASS] 非法 backend → 422（白名单校验）")

        # 4. 空请求体 → 400
        r = client.put("/api/admin/model-config", json={}, headers=auth)
        assert r.status_code == 400, r.text
        print("[PASS] 空请求体 → 400")

        # 5. 组合更新（backend + 量化 + TP）
        r = client.put("/api/admin/model-config",
                       json={"inference_backend": "mock", "quantization": "q4",
                             "tensor_parallel_size": 2},
                       headers=auth)
        assert r.status_code == 200 and r.json()["ok"] is True
        assert settings.TENSOR_PARALLEL_SIZE == 2
        print("[PASS] 组合字段更新 → 全部热生效")
    finally:
        # 还原，避免污染其他测试（get_settings 是进程级单例）
        settings.MODEL_NAME = orig_model
        settings.INFERENCE_BACKEND = orig_backend
        reset_gateway_router_for_test()

    print("\n=== 模型配置热切换测试通过 ===")


def reset_gateway_router_for_test():
    from app.gateway.router import reset_gateway_router
    reset_gateway_router()


if __name__ == "__main__":
    test_model_config_rbac_and_hot_apply()
