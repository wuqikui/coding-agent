"""端到端冒烟测试 - 验证 Task 2/3/4/6 集成后的核心端点。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "ok"
    print(f"[PASS] /api/health -> {data}")


def test_auth_flow():
    # 登录失败（无用户）
    r = client.post("/api/auth/login", json={"username": "nobody", "password": "x"})
    assert r.status_code in (401, 400, 404), r.text
    print(f"[PASS] /api/auth/login (无用户) -> {r.status_code}")

    # /me 未授权
    r = client.get("/api/auth/me")
    assert r.status_code in (401, 400, 403), r.text
    print(f"[PASS] /api/auth/me (无 token) -> {r.status_code}")


def test_gateway_endpoints():
    for endpoint in ("health", "models", "recommend"):
        r = client.get(f"/api/gateway/{endpoint}")
        assert r.status_code == 401, r.text
    r = client.post("/api/gateway/chat", json={"messages": [{"role": "user", "content": "demo"}]})
    assert r.status_code == 401, r.text


def test_knowledge_endpoints():
    r = client.get("/api/knowledge/stats")
    assert r.status_code == 401, r.text
    r = client.post("/api/knowledge/search", json={"channel": "code", "query": "demo"})
    assert r.status_code == 401, r.text


def test_openapi_schema():
    r = client.get("/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    paths = list(schema["paths"].keys())
    print(f"[PASS] /openapi.json 路径数: {len(paths)}")
    for p in sorted(paths):
        print(f"      - {p}")


if __name__ == "__main__":
    test_health()
    test_auth_flow()
    test_gateway_endpoints()
    test_knowledge_endpoints()
    test_openapi_schema()
    print("\n=== 全部冒烟测试通过 ===")
