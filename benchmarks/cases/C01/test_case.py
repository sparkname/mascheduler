import itertools
import pytest
from fastapi.testclient import TestClient
from app.main import app

SEQ = itertools.count(300)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        c.post("/config/rate-limit", json={"window_seconds": 60.0, "max_requests": 100})
        yield c


def test_create_redirect_302_and_click_stats(client):
    u = f"https://example.com/landing/{next(SEQ)}"
    r = client.post("/links", json={"url": u})
    assert r.status_code in (200, 201), r.text
    code = r.json()["code"]
    assert client.get(f"/links/{code}/stats").json()["clicks"] == 0
    for _ in range(3):
        g = client.get(f"/{code}", headers={"X-Client-IP": "10.1.1.1"}, follow_redirects=False)
        assert g.status_code == 302, (g.status_code, g.text)
        assert g.headers["location"] == u
    assert client.get(f"/links/{code}/stats").json()["clicks"] == 3
    assert client.get("/not_exist_code_zzz", follow_redirects=False).status_code == 404


def test_ip_rate_limit_429_and_isolation(client):
    r = client.post("/links", json={"url": f"https://example.com/rl/{next(SEQ)}"})
    code = r.json()["code"]
    client.post("/config/rate-limit", json={"window_seconds": 60.0, "max_requests": 3})
    codes = [client.get(f"/{code}", headers={"X-Client-IP": "10.2.2.2"}, follow_redirects=False).status_code for _ in range(4)]
    assert codes == [302, 302, 302, 429], codes
    # 不同 IP 不受影响
    other = client.get(f"/{code}", headers={"X-Client-IP": "10.9.9.9"}, follow_redirects=False)
    assert other.status_code == 302
    # 限流被拒的 429 不计点击
    assert client.get(f"/links/{code}/stats").json()["clicks"] == 4
    # 恢复高阈值
    client.post("/config/rate-limit", json={"window_seconds": 60.0, "max_requests": 500})
