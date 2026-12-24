import itertools
import pytest
from fastapi.testclient import TestClient
from app.main import app

SEQ = itertools.count(8800)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def make_post(client):
    r = client.post("/posts", json={"title": f"t{next(SEQ)}", "content": "body"})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def test_draft_inaccessible_until_published(client):
    pid = make_post(client)
    assert client.get(f"/posts/{pid}").status_code == 404
    pub = client.post(f"/posts/{pid}/publish")
    assert pub.status_code == 200
    r = client.get(f"/posts/{pid}")
    assert r.status_code == 200 and r.json()["status"] == "published"


def test_comment_count_sync_and_nested_delete(client):
    pid = make_post(client)
    client.post(f"/posts/{pid}/publish")
    c1 = client.post(f"/posts/{pid}/comments", json={"author": "u1", "content": "top1"}).json()["id"]
    c2 = client.post(f"/posts/{pid}/comments", json={"author": "u2", "content": "reply1", "parent_id": c1}).json()["id"]
    c3 = client.post(f"/posts/{pid}/comments", json={"author": "u3", "content": "reply2", "parent_id": c2}).json()["id"]
    other = client.post(f"/posts/{pid}/comments", json={"author": "u4", "content": "top2"}).json()["id"]
    cnt = client.get(f"/posts/{pid}").json()["comment_count"]
    assert cnt == 4
    assert client.delete(f"/comments/{c1}").status_code == 200
    assert client.get(f"/posts/{pid}").json()["comment_count"] == 1
    remaining = [x["id"] for x in client.get(f"/posts/{pid}/comments").json()]
    assert remaining == [other]
    assert client.delete(f"/comments/{other}").status_code == 200
    assert client.get(f"/posts/{pid}").json()["comment_count"] == 0


def test_invalid_parent_rejected(client):
    p1 = make_post(client)
    p2 = make_post(client)
    ca = client.post(f"/posts/{p1}/comments", json={"author": "a", "content": "x"}).json()["id"]
    bad = client.post(f"/posts/{p2}/comments", json={"author": "b", "content": "y", "parent_id": ca})
    assert bad.status_code == 400
