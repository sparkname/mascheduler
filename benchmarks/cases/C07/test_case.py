import pytest
from fastapi.testclient import TestClient
from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as c:
        c.post("/gw/config", json={"valid_tokens": ["demo-token"], "rate_limit": 1000, "rate_window_sec": 60})
        yield c


def test_no_token_401_and_bad_token_401(client):
    r = client.get("/api/hello")
    assert r.status_code == 401 and r.headers.get("x-response-time")
    bad = client.get("/api/hello", headers={"Authorization": "Bearer wrong-token"})
    assert bad.status_code == 401


def test_normal_proxy_and_unknown_route_404(client):
    r = client.get("/api/hello", headers={"Authorization": "Bearer demo-token"})
    assert r.status_code == 200 and r.json()["msg"] == "hello"
    assert r.headers.get("x-response-time")
    nf = client.get("/api/not-exist-xyz", headers={"Authorization": "Bearer demo-token"})
    assert nf.status_code == 404


def test_route_rate_limit_429(client):
    client.post("/gw/config", json={"rate_limit": 3, "rate_window_sec": 60})
    hdr = {"Authorization": "Bearer demo-token"}
    codes = [client.get("/api/orders", headers=hdr).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429], codes


def test_request_logs_recorded(client):
    hdr = {"Authorization": "Bearer demo-token"}
    client.get("/api/hello", headers=hdr)
    logs = client.get("/gw/logs").json()
    assert isinstance(logs, list) and len(logs) > 0
    assert any(l.get("path") == "/api/hello" and l.get("status_code") == 200 for l in logs)
