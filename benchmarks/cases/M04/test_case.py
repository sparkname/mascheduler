import itertools
import pytest
from fastapi.testclient import TestClient
from app.main import app

SEQ = itertools.count(700)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def mk(client, title, tags, due):
    r = client.post("/todos", json={"title": f"{title}_{next(SEQ)}", "tags": tags, "due_ts": due})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def test_tag_filter_and_due_sort(client):
    a = mk(client, "a", ["work_tag_x", "u"], 300.0)
    b = mk(client, "b", ["home_tag_x"], 100.0)
    c = mk(client, "c", ["work_tag_x"], None)
    d = mk(client, "d", ["work_tag_x"], 200.0)
    by_tag = client.get("/todos", params={"tag": "work_tag_x"}).json()
    ids = {t["id"] for t in by_tag}
    assert {a, c, d} <= ids and b not in ids
    asc = client.get("/todos", params={"tag": "work_tag_x", "sort_by_due": "asc"}).json()
    assert [t["id"] for t in asc if t["id"] in {a, c, d}] == [d, a, c]
    desc = client.get("/todos", params={"tag": "work_tag_x", "sort_by_due": "desc"}).json()
    assert [t["id"] for t in desc if t["id"] in {a, c, d}] == [a, d, c]


def test_batch_status_and_soft_delete(client):
    x = mk(client, "x", ["batch"], 10)
    y = mk(client, "y", ["batch"], 20)
    r = client.post("/todos/batch_status", json={"ids": [x, y, 999999], "status": "done"})
    assert r.status_code == 200 and r.json()["updated"] == 2
    assert client.get(f"/todos/{x}").json()["status"] == "done"
    dr = client.delete(f"/todos/{x}")
    assert dr.status_code == 200
    listed = [t["id"] for t in client.get("/todos").json()]
    assert x not in listed and y in listed
    assert client.get(f"/todos/{x}").status_code == 404
