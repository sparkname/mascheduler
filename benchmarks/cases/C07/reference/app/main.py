import time
from collections import defaultdict, deque
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

app = FastAPI(title="API Gateway Core")
_cfg = {"tokens": ["demo-token"], "rate_limit": 1000, "rate_window_sec": 60.0}
_buckets: dict[str, deque] = defaultdict(deque)
_logs: list[dict] = []


class GwConfig(BaseModel):
    valid_tokens: list[str] | None = None
    rate_limit: int | None = None
    rate_window_sec: float | None = None


@app.middleware("http")
async def gateway_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    path = request.url.path
    if path.startswith("/api/"):
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        if not token or token not in _cfg["tokens"]:
            status = 401
            resp = JSONResponse({"detail": "unauthorized"}, status_code=401)
        else:
            now = time.monotonic()
            dq = _buckets[path]
            while dq and now - dq[0] >= _cfg["rate_window_sec"]:
                dq.popleft()
            if len(dq) >= _cfg["rate_limit"]:
                status = 429
                resp = JSONResponse({"detail": "rate limited"}, status_code=429)
            else:
                dq.append(now)
                resp = await call_next(request)
                status = resp.status_code
    else:
        resp = await call_next(request)
        status = resp.status_code
    cost_ms = (time.perf_counter() - t0) * 1000.0
    resp.headers["X-Response-Time"] = f"{cost_ms:.3f}"
    if not path.startswith("/gw/logs"):
        _logs.append({"path": path, "status_code": status, "ts": time.time()})
    return resp


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/gw/config")
def gw_config(b: GwConfig):
    if b.valid_tokens is not None:
        _cfg["tokens"] = list(b.valid_tokens)
    if b.rate_limit is not None:
        _cfg["rate_limit"] = int(b.rate_limit)
    if b.rate_window_sec is not None:
        _cfg["rate_window_sec"] = float(b.rate_window_sec)
    _buckets.clear()
    return {"ok": True}


@app.get("/gw/logs")
def gw_logs():
    return list(_logs)


@app.get("/api/hello")
def api_hello():
    return {"msg": "hello"}


@app.get("/api/orders")
def api_orders():
    return {"orders": []}
