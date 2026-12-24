from solution import Leaderboard


def test_tie_order_by_first_reach_time():
    lb = Leaderboard()
    lb.update_score("B", 10, ts=100.0)
    lb.update_score("A", 10, ts=105.0)
    # B 先达到 10 分，所以 B 在 A 前
    top = lb.top_k(2)
    assert top[0][0] == "B" and top[1][0] == "A"
    assert lb.rank("B") == 1 and lb.rank("A") == 2


def test_score_update_reorders_rank():
    lb = Leaderboard()
    lb.update_score("u1", 10, ts=1.0)
    lb.update_score("u2", 20, ts=2.0)
    lb.update_score("u3", 15, ts=3.0)
    assert lb.top_k(3) == [("u2", 20), ("u3", 15), ("u1", 10)]
    lb.update_score("u1", 25, ts=4.0)
    assert lb.top_k(2)[0][0] == "u1"
    assert lb.rank("u1") == 1 and lb.rank("u2") == 2
    assert lb.rank("ghost") is None


def test_snapshot_isolation_and_topk_limit():
    lb = Leaderboard()
    for i in range(5):
        lb.update_score(f"p{i}", 10 + i, ts=10.0 + i)
    snap = lb.snapshot()
    assert snap["p4"] == 14
    lb.update_score("p0", 100, ts=99.0)
    assert snap["p0"] == 10 and snap["p4"] == 14
    assert len(lb.top_k(3)) == 3 and lb.top_k(3)[0][0] == "p0"
    assert lb.top_k(0) == []
