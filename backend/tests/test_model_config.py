"""模型配置热切换测试（PUT /api/admin/model-config）。

覆盖：
- 非 admin 调用 → 403（RBAC）
- admin 修改 model_name → 热生效（GET /stats 立即反映）
- 非法 backend → 400（pydantic 白名单）
- 空请求体 → 400
- 测试后恢复原 settings，避免污染其他测试
"""
import asyncio
import json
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


def test_model_config_preserves_runtime_on_save_failure(monkeypatch):
    from app.api import admin
    from app.core.exceptions import AppError

    _seed("admin", _ADMIN)
    previous = get_settings().MODEL_NAME

    def fail_save(_):
        raise AppError("无法保存模型配置", status_code=500)

    monkeypatch.setattr(admin, "_persist_env", fail_save)
    response = client.put(
        "/api/admin/model-config",
        json={"model_name": "unsaved-model"},
        headers={"Authorization": "Bearer " + _login(_ADMIN)},
    )
    assert response.status_code == 500
    assert get_settings().MODEL_NAME == previous


def test_persist_env_preserves_unrelated_settings(tmp_path, monkeypatch):
    from dotenv import dotenv_values
    from app.api.admin import _persist_env

    monkeypatch.chdir(tmp_path)
    env = tmp_path / ".env"
    env.write_text("MODEL_NAME=old\nOTHER='line 1\nMODEL_NAME=keep'\n", encoding="utf-8")
    assert _persist_env({"MODEL_NAME": "team's coder"}) == [str(env)]
    assert dotenv_values(env) == {"MODEL_NAME": "team's coder", "OTHER": "line 1\nMODEL_NAME=keep"}


def test_legacy_adapters_keep_http_and_sse_behaviour():
    import httpx
    from app.gateway.adapters.llama_cpp import LlamaCppAdapter
    from app.gateway.adapters.vllm import VllmAdapter

    def respond(request):
        if request.url.path == "/health":
            return httpx.Response(200)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "default-model"}]})
        assert request.method == "POST"
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content)
        if not payload["stream"]:
            return httpx.Response(200, json={"choices": [{"message": {"content": payload["model"]}}]})
        assert payload["model"] == "override-model"
        return httpx.Response(
            200,
            text=(
                ': heartbeat\ndata: invalid\ndata: {"choices": []}\n'
                'data: {"choices": [{"delta": {"content": "ok"}}]}\ndata: [DONE]\n'
                'data: {"choices": [{"delta": {"content": "ignored"}}]}\n'
            ),
        )

    async def run():
        for adapter_type in (VllmAdapter, LlamaCppAdapter):
            adapter = adapter_type("http://inference.test/", "default-model")
            await adapter._client.aclose()
            async with httpx.AsyncClient(
                base_url="http://inference.test", transport=httpx.MockTransport(respond),
            ) as http_client:
                adapter._client = http_client
                assert await adapter.health()
                assert await adapter.list_models() == [{"id": "default-model"}]
                assert await adapter.chat([], "", 0.0, 16, False) == "default-model"
                stream = await adapter.chat([], "override-model", 0.0, 16, True)
                assert [chunk async for chunk in stream] == ["ok"]

    asyncio.run(run())


def test_cloud_and_lan_generate_through_same_pipeline(tmp_path, monkeypatch):
    import httpx
    from app.gateway.adapters.mock import MockAdapter
    from app.gateway.adapters.openai_compatible import OpenAICompatibleAdapter
    from app.gateway.connection import ModelConnection, save_connection
    from app.gateway.router import reset_gateway_router

    _seed("admin", _ADMIN)
    _seed("dev", _DEV)
    headers = {"Authorization": "Bearer " + _login(_ADMIN)}
    dev_headers = {"Authorization": "Bearer " + _login(_DEV)}
    settings = get_settings()
    monkeypatch.setattr(settings, "AUDIT_LOG_PATH", str(tmp_path / "audit"))
    monkeypatch.setattr(settings, "ALLOW_CLOUD_INFERENCE", False)
    cloud = {
        "mode": "cloud", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_name": "review-cloud", "api_key": "test-cloud-key",
    }
    lan = ModelConnection(mode="lan", base_url="http://127.0.0.1:8080/v1", model_name="review-lan")
    path = "/api/admin/model-connection"
    requests = []
    change_during_job = False
    mock = MockAdapter()

    async def respond(request):
        nonlocal change_during_job
        payload = json.loads(request.content)
        requests.append((request.url.host, request.url.path, request.headers.get("Authorization"), payload["model"]))
        if request.headers.get("Authorization") == "Bearer rejected":
            return httpx.Response(401, json={"error": "rejected"})
        if change_during_job:
            save_connection(settings, lan)
            reset_gateway_router()
            change_during_job = False
        result = await mock.chat(payload["messages"], "", 0, 10, False)
        return httpx.Response(200, json={"choices": [{"message": {"content": result}}]})

    transport = httpx.MockTransport(respond)
    original_client = httpx.AsyncClient

    def fake_client(adapter, timeout=300):
        key = adapter.profile.api_key
        return original_client(
            base_url=adapter.profile.base_url + "/", timeout=timeout, transport=transport,
            headers={"Authorization": "Bearer " + key.get_secret_value()} if key else {},
        )

    monkeypatch.setattr(OpenAICompatibleAdapter, "_client", fake_client)
    reset_gateway_router()
    try:
        assert client.put(path, json=cloud, headers=dev_headers).status_code == 403
        assert client.post(path + "/test", json=cloud, headers=headers).status_code == 403
        assert client.put(path, json=cloud, headers=headers).status_code == 403
        assert not requests
        monkeypatch.setattr(settings, "ALLOW_CLOUD_INFERENCE", True)
        rejected = client.post(path + "/test", json={**cloud, "api_key": "rejected"}, headers=headers)
        assert rejected.status_code == 400 and "鉴权" in rejected.json()["error"]
        assert client.post(path + "/test", json=cloud, headers=headers).status_code == 200
        saved = client.put(path, json=cloud, headers=headers)
        assert saved.status_code == 200 and saved.json()["api_key_configured"]
        assert "test-cloud-key" not in saved.text
        assert "test-cloud-key" not in client.get(path, headers=headers).text

        monkeypatch.setattr(settings, "ALLOW_CLOUD_INFERENCE", False)
        reset_gateway_router()
        assert not client.get("/api/gateway/connection", headers=headers).json()["configured"]
        assert client.post("/api/agent/generate", headers=headers, json={
            "messages": [{"role": "user", "content": "Generate Python"}],
        }).status_code == 503
        monkeypatch.setattr(settings, "ALLOW_CLOUD_INFERENCE", True)
        # 重建网关会重新读取保存的连接。第一节点运行时切到内网，当前任务仍须使用云端。
        reset_gateway_router()
        assert client.get("/api/gateway/connection", headers=headers).json()["mode"] == "cloud"
        assert client.post("/api/agent/generate", headers=headers, json={
            "connection_mode": "lan", "messages": [{"role": "user", "content": "Generate Python"}],
        }).status_code == 409
        requests.clear()
        change_during_job = True
        request = {"messages": [{"role": "user", "content": "Generate a Python calculator"}]}
        cloud_result = client.post("/api/agent/generate", json=request, headers=headers)
        assert cloud_result.status_code == 200, cloud_result.text
        assert cloud_result.json()["run_result"]["build"]["status"] == "passed"
        assert len(requests) >= 3
        assert set(requests) == {(
            "dashscope.aliyuncs.com", "/compatible-mode/v1/chat/completions", "Bearer test-cloud-key", "review-cloud",
        )}

        requests.clear()
        lan_result = client.post("/api/agent/generate", json={**request, "stream": True}, headers=headers)
        assert lan_result.status_code == 200
        chunks = [json.loads(line[6:]) for line in lan_result.text.splitlines()
                  if line.startswith("data: ") and line != "data: [DONE]"]
        assert chunks[-1]["node"] == "finalizer"
        assert chunks[-1]["meta"]["status"] == "done"
        assert set(requests) == {("127.0.0.1", "/v1/chat/completions", None, "review-lan")}
    finally:
        reset_gateway_router()


if __name__ == "__main__":
    test_model_config_rbac_and_hot_apply()
