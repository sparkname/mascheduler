import itertools
import pytest
from fastapi.testclient import TestClient
from app.main import app

SEQ = itertools.count(50000)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def setup_class_students(client):
    tag = next(SEQ)
    cls = f"class_{tag}"
    sids = []
    for i in range(4):
        r = client.post("/students", json={"name": f"s{i}_{tag}", "class_name": cls})
        assert r.status_code in (200, 201)
        sids.append(r.json()["id"])
    c1 = client.post("/courses", json={"name": f"math_{tag}"}).json()["id"]
    c2 = client.post("/courses", json={"name": f"eng_{tag}"}).json()["id"]
    other_sids = [client.post("/students", json={"name": f"o{i}_{tag}", "class_name": f"other_{tag}"}).json()["id"] for i in range(3)]
    # 本班分数 80, 90, None(缺考), 50 -> 均分 (80+90+50)/3 = 73.33，及格率 2/3 = 0.67
    vals = [(sids[0], c1, 80), (sids[1], c1, 90), (sids[2], c1, None), (sids[3], c1, 50),
            (other_sids[0], c2, 70), (other_sids[1], c2, 60), (other_sids[2], c2, 40)]
    for sid, cid, sc in vals:
        rr = client.post("/scores", json={"student_id": sid, "course_id": cid, "score": sc})
        assert rr.status_code in (200, 201), rr.text
    return cls, sids, c1, c2


def test_class_stats_ignore_absent_and_rounding(client):
    cls, _sids, _c1, _c2 = setup_class_students(client)
    r = client.get(f"/classes/{cls}/stats")
    assert r.status_code == 200
    d = r.json()
    assert abs(d["avg_score"] - 73.33) < 1e-6
    assert abs(d["pass_rate"] - 0.67) < 1e-6
    assert d["valid_count"] == 3


def test_ranking_desc_with_absent_last(client):
    _cls, sids, c1, _c2 = setup_class_students(client)
    rows = client.get(f"/courses/{c1}/ranking").json()
    assert isinstance(rows, list) and len(rows) >= 4
    mine = [x for x in rows if x["student_id"] in sids]
    assert mine[0]["score"] == 90 and mine[-1]["score"] is None
    scores = [x["score"] for x in mine]
    non_null = [s for s in scores if s is not None]
    assert non_null == sorted(non_null, reverse=True)


def test_score_upsert_and_pagination_total(client):
    cls, sids, c1, _c2 = setup_class_students(client)
    client.post("/scores", json={"student_id": sids[3], "course_id": c1, "score": 60})
    before = client.get("/scores", params={"limit": 100, "offset": 0}).json()["total"]
    page1 = client.get("/scores", params={"limit": 2, "offset": 0}).json()
    assert page1["total"] == before and len(page1["items"]) == 2
    last_page = client.get("/scores", params={"limit": 2, "offset": before - 1}).json()
    assert len(last_page["items"]) == 1
