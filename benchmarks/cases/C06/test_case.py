import itertools
import pytest
from fastapi.testclient import TestClient
from app.main import app

SEQ = itertools.count(900)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def ta():
    return {"X-Tenant-ID": "tenantA", "X-User-Role": "admin"}


def tb():
    return {"X-Tenant-ID": "tenantB", "X-User-Role": "admin"}


def test_row_level_tenant_isolation_read_write():
    with TestClient(app) as client:
        r = client.post("/resources", json={"name": f"docA_{next(SEQ)}", "content": "A-secret"}, headers=ta())
        assert r.status_code in (200, 201), r.text
        rid = r.json()["id"]
        assert client.get(f"/resources/{rid}", headers=ta()).status_code == 200
        cross = client.get(f"/resources/{rid}", headers=tb())
        assert cross.status_code in (403, 404)
        upd = client.put(f"/resources/{rid}", json={"name": "HACKED_BY_B"}, headers=tb())
        assert upd.status_code in (403, 404)
        assert client.get(f"/resources/{rid}", headers=ta()).json()["name"] != "HACKED_BY_B"
        list_b = client.get("/resources", headers=tb()).json()
        assert all(x["id"] != rid for x in list_b)


def test_rbac_role_guard_on_endpoints():
    with TestClient(app) as client:
        viewer = {"X-Tenant-ID": "tenantA", "X-User-Role": "viewer"}
        r = client.post("/resources", json={"name": "viewer_try", "content": "x"}, headers=viewer)
        assert r.status_code == 403
        adm = client.post("/admin/users", json={"username": f"u_{next(SEQ)}"}, headers=ta())
        assert adm.status_code in (200, 201)
        denied = client.post("/admin/users", json={"username": "bad_user"}, headers=viewer)
        assert denied.status_code == 403
