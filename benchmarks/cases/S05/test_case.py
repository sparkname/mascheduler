from solution import parse_access_logs

VALID = [
    '10.0.0.1 - u [10/Oct/2024:13:00:01 +0000] "GET /api/a?x=1 HTTP/1.1" 200 100 "-" "curl" 10.5',
    '10.0.0.2 - u [10/Oct/2024:13:00:02 +0000] "POST /api/b HTTP/1.1" 404 20 "-" "ua" 20',
    '10.0.0.3 - u [10/Oct/2024:13:00:03 +0000] "GET /api/a HTTP/1.1" 200 100 "-" "ua" 29.5',
    '10.0.0.4 - u [10/Oct/2024:13:00:04 +0000] "GET /api/c HTTP/1.1" 500 5 "-" "ua" 40.0',
]


def test_exact_stats_ignore_dirty_lines():
    dirty = [
        "",
        "   ",
        "garbage line without quotes 200",
        '10.0.0.9 - - [x] "GET /bad HTTP/1.1" BADSTATUS 10 "-" "ua" 5.0',
        '10.0.0.9 - - [x] "GET /badlat HTTP/1.1" 200 10 "-" "ua" not-a-number',
    ]
    res = parse_access_logs(dirty + VALID + ["", "junk"])
    assert res["status_counts"] == {200: 2, 404: 1, 500: 1}
    assert all(isinstance(k, int) for k in res["status_counts"])
    assert res["top_paths"][:2] == [("/api/a", 2), ("/api/b", 1)]
    assert res["top_paths"][2] in [("/api/b", 1), ("/api/c", 1)] and len(res["top_paths"]) == 3
    assert abs(res["avg_latency_ms"] - 25.0) < 1e-9


def test_topn_tiebreak_and_limit():
    lines = []
    for p in ["/z", "/m", "/a"]:
        lines.append(f'1.1.1.1 - - [x] "GET {p} HTTP/1.1" 200 1 "-" "ua" 10')
    for i in range(12):
        lines.append(f'1.1.1.1 - - [x] "GET /p{i:02d} HTTP/1.1" 200 1 "-" "ua" 10')
    res = parse_access_logs(lines)
    assert len(res["top_paths"]) == 10
    assert res["top_paths"][0] == ("/a", 1)
    paths = [p for p, _ in res["top_paths"]]
    assert paths == sorted(paths)
    assert res["avg_latency_ms"] == 10.0


def test_empty_and_all_dirty():
    for inp in ([], ["", "  \n", "broken"]):
        res = parse_access_logs(inp)
        assert res == {"status_counts": {}, "top_paths": [], "avg_latency_ms": 0.0}
