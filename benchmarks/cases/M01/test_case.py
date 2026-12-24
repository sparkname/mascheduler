import itertools
import time
import pytest
from fastapi.testclient import TestClient
from app.main import app

IDS = itertools.count(1000)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def make_book(client, copies=2):
    tag = next(IDS)
    r = client.post("/books", json={"title": f"Book{tag}", "author": "A", "isbn": f"ISBN-{tag}", "total_copies": copies})
    assert r.status_code in (200, 201), r.text
    data = r.json()
    assert "id" in data and data["available_copies"] == copies
    return data["id"]


def test_copy_decrement_and_out_of_stock_409(client):
    bid = make_book(client, copies=1)
    r1 = client.post("/borrow", json={"book_id": bid, "user_id": "alice", "days": 5})
    assert r1.status_code == 200, r1.text
    assert r1.json()["status"] == "borrowed"
    assert client.get(f"/books/{bid}").json()["available_copies"] == 0
    r2 = client.post("/borrow", json={"book_id": bid, "user_id": "bob"})
    assert r2.status_code == 409
    assert client.get(f"/books/{bid}").json()["available_copies"] == 0


def test_return_restores_stock_and_double_return_400(client):
    bid = make_book(client, copies=1)
    lid = client.post("/borrow", json={"book_id": bid, "user_id": "u1"}).json()["loan_id"]
    rr = client.post("/return", json={"loan_id": lid})
    assert rr.status_code == 200 and rr.json()["status"] == "returned"
    assert client.get(f"/books/{bid}").json()["available_copies"] == 1
    assert client.post("/return", json={"loan_id": lid}).status_code == 400
    assert client.post("/return", json={"loan_id": 99999999}).status_code == 404


def test_overdue_marking(client):
    bid = make_book(client, copies=3)
    lid = client.post("/borrow", json={"book_id": bid, "user_id": "late_user", "days": -1}).json()["loan_id"]
    rows = client.get("/loans", params={"user_id": "late_user"}).json()
    rec = next(x for x in rows if x["id"] == lid)
    assert rec["status"] == "overdue"
    assert client.post("/return", json={"loan_id": lid}).status_code == 200
    rec2 = next(x for x in client.get("/loans", params={"user_id": "late_user"}).json() if x["id"] == lid)
    assert rec2["status"] == "returned"


def test_missing_book_404(client):
    assert client.post("/borrow", json={"book_id": 98765432, "user_id": "x"}).status_code == 404
