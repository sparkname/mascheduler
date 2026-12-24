import itertools
import time
from collections import defaultdict, deque
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

app = FastAPI(title="Short Link Rate-Limited Service")
_seq = itertools.count(100000)
ALPHA = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_links: dict[str, dict] = {}
_win_sec = 60.0
_max_req = 100
_hits: dict[str, deque] = defaultdict(deque)


class LinkIn(BaseModel):
    url: str
    expire_seconds: float | None = None


class RateCfg(BaseModel):
    window_seconds: float
    max_requests: int


def _b62(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n, 62)
        s = ALPHA[r] + s
    return s or "0"


@app.post("/links", status_code=201)
def create_link(b: LinkIn):
    code = _b62(next(_seq))
    _links[code] = {"url": b.url, "clicks": 0, "created_at": time.time()}
    return {"code": code, "url": b.url}


@app.post("/config/rate-limit")
def set_rate(b: RateCfg):
    global _win_sec, _max_req
    _win_sec = float(b.window_seconds)
    _max_req = int(b.max_requests)
    _hits.clear()
    return {"ok": True, "window_seconds": _win_sec, "max_requests": _max_req}


@app.get("/links/{code}/stats")
def stats(code: str):
    if code not in _links:
        raise HTTPException(status_code=404, detail="not found")
    return {"code": code, "clicks": _links[code]["clicks"]}


@app.get("/{code}")
def redirect(code: str, request: Request):
    ip = request.headers.get("x-client-ip") or (request.client.host if request.client else "unknown")
    now = time.time()
    dq = _hits[ip]
    while dq and now - dq[0] >= _win_sec:
        dq.popleft()
    if len(dq) >= _max_req:
        raise HTTPException(status_code=429, detail="rate limit exceeded")
    dq.append(now)
    item = _links.get(code)
    if item is None:
        raise HTTPException(status_code=404, detail="short code not found")
    item["clicks"] += 1
    return RedirectResponse(url=item["url"], status_code=302)
