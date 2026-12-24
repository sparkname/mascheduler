import re
from collections import Counter

REQ_RE = re.compile(r'"([^"]*)"')
STATUS_RE = re.compile(r'^\s*(\d{3})\b')


def parse_access_logs(lines: list[str]) -> dict:
    status_counts: Counter = Counter()
    path_counts: Counter = Counter()
    lat_sum = 0.0
    valid = 0
    for raw in lines or []:
        if not raw or not raw.strip():
            continue
        m = REQ_RE.search(raw)
        if not m:
            continue
        req_parts = m.group(1).split()
        if len(req_parts) < 2:
            continue
        path = req_parts[1].split("?", 1)[0]
        tail = raw[m.end():].strip().split()
        tail_lat = raw.strip().split()
        if len(tail) < 2 or not tail_lat:
            continue
        if not tail[0].isdigit():
            continue
        try:
            status = int(tail[0])
            lat = float(tail_lat[-1])
        except ValueError:
            continue
        status_counts[status] += 1
        path_counts[path] += 1
        lat_sum += lat
        valid += 1
    ranked = sorted(path_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    return {
        "status_counts": dict(status_counts),
        "top_paths": ranked,
        "avg_latency_ms": round(lat_sum / valid, 2) if valid else 0.0,
    }
