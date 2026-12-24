"""Sealed case specs C01-C10 (hard multi-service collaboration tasks, §9.3)."""
from __future__ import annotations

from textwrap import dedent

HARD_CASES: list[dict] = [
    # ------------------------------------------------------------------ C01
    {
        "id": "C01",
        "title": "带限流与统计的短链服务",
        "level": "hard",
        "kind": "fastapi",
        "requirement": "完整短链 Web 服务：短码生成、302 跳转、按访问者 IP 滑动窗口限流、点击量统计查询接口与限流阈值配置",
        "preferred_role_hints": ["api", "python", "algorithm"],
        "contract": (
            "交付 app/main.py 暴露 app（FastAPI + SQLite，内存库须 StaticPool + check_same_thread=False 或临时文件 SQLite）。"
            "路由请直接用 @app.post / @app.get 装饰器声明，不要用单一 catch-all 路由。严格实现以下接口：\n"
            "1. POST /links：JSON {\"url\": str}（可加可选 expire_seconds 参数）-> 200/201 返回 JSON 含 `code`（非空字符串短码）。\n"
            "2. GET /{code}：短码存在则执行点击统计 clicks+1 并返回 HTTP 302（响应头 `Location` 等于原始 url）；短码不存在返回 404。"
            "注意：限流针对此跳转接口按访客 IP 生效，访客 IP 优先取请求头 `X-Client-IP`（若有），否则取 request.client.host。"
            "按请求到达滑动窗口计数：窗口内前 max_requests 次请求放行（短码存在则 302，不存在的短码不计点击），第 max_requests+1 次起返回 HTTP 429。"
            "不同访客 IP 的限流计数相互独立。\n"
            "3. GET /links/{code}/stats -> 200：返回 JSON {\"code\": code, \"clicks\": int}（clicks 为成功 302 跳转的次数；被限流 429 或 404 不增加点击；"
            "新创建未跳转时 clicks 为 0；短码不存在返回 404）。\n"
            "4. POST /config/rate-limit：JSON {\"window_seconds\": float, \"max_requests\": int} -> 200，更新限流窗口与最大请求数并清空旧限流计数（方便配置立即生效），返回含 `ok`（True）或配置的 JSON。\n"
            "默认限流参数建议 window_seconds=60, max_requests=100。README.md 写明 uvicorn 启动命令与接口列表。"
        ),
        "test_code": dedent(
            '''
            import itertools
            import pytest
            from fastapi.testclient import TestClient
            from app.main import app

            SEQ = itertools.count(300)


            @pytest.fixture(scope="module")
            def client():
                with TestClient(app) as c:
                    c.post("/config/rate-limit", json={"window_seconds": 60.0, "max_requests": 100})
                    yield c


            def test_create_redirect_302_and_click_stats(client):
                u = f"https://example.com/landing/{next(SEQ)}"
                r = client.post("/links", json={"url": u})
                assert r.status_code in (200, 201), r.text
                code = r.json()["code"]
                assert client.get(f"/links/{code}/stats").json()["clicks"] == 0
                for _ in range(3):
                    g = client.get(f"/{code}", headers={"X-Client-IP": "10.1.1.1"}, follow_redirects=False)
                    assert g.status_code == 302, (g.status_code, g.text)
                    assert g.headers["location"] == u
                assert client.get(f"/links/{code}/stats").json()["clicks"] == 3
                assert client.get("/not_exist_code_zzz", follow_redirects=False).status_code == 404


            def test_ip_rate_limit_429_and_isolation(client):
                r = client.post("/links", json={"url": f"https://example.com/rl/{next(SEQ)}"})
                code = r.json()["code"]
                client.post("/config/rate-limit", json={"window_seconds": 60.0, "max_requests": 3})
                codes = [client.get(f"/{code}", headers={"X-Client-IP": "10.2.2.2"}, follow_redirects=False).status_code for _ in range(4)]
                assert codes == [302, 302, 302, 429], codes
                # 不同 IP 不受影响
                other = client.get(f"/{code}", headers={"X-Client-IP": "10.9.9.9"}, follow_redirects=False)
                assert other.status_code == 302
                # 限流被拒的 429 不计点击
                assert client.get(f"/links/{code}/stats").json()["clicks"] == 4
                # 恢复高阈值
                client.post("/config/rate-limit", json={"window_seconds": 60.0, "max_requests": 500})
            '''
        ).strip(),
        "reference": {
            "app/__init__.py": "",
            "app/main.py": dedent(
                '''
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
                '''
            ).strip(),
            "README.md": "# 限流短链服务\n\n## 快速启动\n`uvicorn app.main:app --port 8000`\n\n## 接口列表\nPOST /links, GET /{code}, GET /links/{code}/stats, POST /config/rate-limit\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "app/main.py", "min_bytes": 300},
            {
                "type": "openapi_paths",
                "name": "OpenAPI 声明短链、统计与限流配置路径",
                "routes": [["POST", "/links"], ["POST", "/config/rate-limit"]],
            },
            {"type": "schema_tokens", "tokens": ["clicks", "302", "429"]},
            {
                "type": "readme",
                "name": "README 启动与接口说明",
                "min_chars": 120,
                "must_contain": ["uvicorn", "/links"],
            },
        ],
    },
    # ------------------------------------------------------------------ C02
    {
        "id": "C02",
        "title": "秒杀抢购防超卖系统",
        "level": "hard",
        "kind": "module",
        "requirement": "模拟活动商品秒杀服务：库存预热、抢购接口原子扣减、防重复抢购（一人限购）、订单生成与售罄状态查询",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 SeckillService()（无参构造，内部使用 threading.Lock 或等价原子同步机制保证高并发不超卖）。方法：\n"
            "- create_activity(product_name: str, stock: int, limit_per_user: int = 1) -> int：创建秒杀活动返回 activity_id（库存预热 stock 件，stock>=0，limit_per_user 表示同一用户最多购买件数）。\n"
            "- seckill(user_id: str, activity_id: int, qty: int = 1) -> int：抢购下单，成功生成订单返回 order_id (int)。"
            "以下任一不满足均抛 ValueError 且不改变库存与订单：活动不存在；qty<=0；剩余库存 < qty（售罄或库存不够）；"
            "该 user_id 在此活动已购件数 + qty > limit_per_user（一人限购，防重复抢购）。\n"
            "- get_status(activity_id: int) -> dict：返回 {\"stock\": int, \"sold\": int, \"remaining\": int, \"sold_out\": bool}，"
            "其中 stock 为初始总库存、sold 为已成交件数、remaining 为剩余可售库存、sold_out 为 remaining==0 的布尔值；活动不存在抛 ValueError。\n"
            "高并发测试会并发发起远超库存的请求，成交总件数必须严格 <= stock 且库存绝不出现负数。"
        ),
        "test_code": dedent(
            '''
            from concurrent.futures import ThreadPoolExecutor
            from solution import SeckillService


            def test_high_concurrency_no_oversell():
                s = SeckillService()
                aid = s.create_activity("限量手机", stock=12, limit_per_user=1)

                def rush(i):
                    try:
                        return s.seckill(f"user_{i}", aid, 1)
                    except ValueError:
                        return None

                with ThreadPoolExecutor(max_workers=24) as ex:
                    res = list(ex.map(rush, range(80)))
                ok_ids = [x for x in res if x is not None]
                assert len(ok_ids) == 12
                assert len(set(ok_ids)) == 12
                st = s.get_status(aid)
                assert st == {"stock": 12, "sold": 12, "remaining": 0, "sold_out": True}
                for i in range(80, 100):
                    try:
                        s.seckill(f"late_{i}", aid, 1)
                        raise AssertionError("sold out must raise")
                    except ValueError:
                        pass


            def test_per_user_limit_and_status():
                s = SeckillService()
                aid = s.create_activity("券", stock=10, limit_per_user=1)
                s.seckill("vip", aid, 1)
                try:
                    s.seckill("vip", aid, 1)
                    raise AssertionError("duplicate user must fail")
                except ValueError:
                    pass
                assert s.get_status(aid)["remaining"] == 9
                assert s.get_status(aid)["sold_out"] is False


            def test_bulk_qty_limit():
                s = SeckillService()
                aid = s.create_activity("套装", stock=10, limit_per_user=2)
                s.seckill("a", aid, 2)
                try:
                    s.seckill("a", aid, 1)
                    raise AssertionError("user qty limit exceeded")
                except ValueError:
                    pass
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import threading


                class SeckillService:
                    def __init__(self):
                        self._lock = threading.Lock()
                        self._acts: dict[int, dict] = {}
                        self._next_act = 1
                        self._next_order = 1

                    def create_activity(self, product_name: str, stock: int, limit_per_user: int = 1) -> int:
                        if stock < 0 or limit_per_user <= 0:
                            raise ValueError("invalid stock or limit")
                        with self._lock:
                            aid = self._next_act
                            self._next_act += 1
                            self._acts[aid] = {"name": product_name, "stock": int(stock), "sold": 0, "limit": int(limit_per_user), "bought": {}}
                            return aid

                    def seckill(self, user_id: str, activity_id: int, qty: int = 1) -> int:
                        if qty <= 0:
                            raise ValueError("qty must be positive")
                        with self._lock:
                            a = self._acts.get(activity_id)
                            if a is None:
                                raise ValueError("activity not found")
                            if a["stock"] - a["sold"] < qty:
                                raise ValueError("sold out")
                            bought = a["bought"].get(user_id, 0)
                            if bought + qty > a["limit"]:
                                raise ValueError("per-user limit exceeded")
                            a["sold"] += qty
                            a["bought"][user_id] = bought + qty
                            oid = self._next_order
                            self._next_order += 1
                            return oid

                    def get_status(self, activity_id: int) -> dict:
                        with self._lock:
                            a = self._acts.get(activity_id)
                            if a is None:
                                raise ValueError("activity not found")
                            remaining = a["stock"] - a["sold"]
                            return {"stock": a["stock"], "sold": a["sold"], "remaining": remaining, "sold_out": remaining == 0}
                '''
            ).strip(),
            "README.md": "# 秒杀防超卖\n\n## 快速开始\nSeckillService 提供活动创建、抢购与状态查询。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 200},
            {
                "type": "regex",
                "name": "并发锁或事务原子保护",
                "pattern": r"\bLock\b|BEGIN IMMEDIATE|Semaphore",
                "must": True,
            },
            {"type": "schema_tokens", "tokens": ["create_activity", "seckill", "get_status"]},
        ],
    },
    # ------------------------------------------------------------------ C03
    {
        "id": "C03",
        "title": "进程内消息队列与订阅推送",
        "level": "hard",
        "kind": "module",
        "requirement": "实现支持主题（Topic）订阅、消费者组偏移量确认、消息重投（未 ack 超时重发）与死信队列的轻量消息服务",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 MessageBroker(ack_timeout: float = 5.0, max_retries: int = 3)。方法签名与规则：\n"
            "- subscribe(topic: str, consumer: str) -> None：订阅者 consumer 订阅主题 topic（幂等）。本服务采用**发布订阅广播模式**：每个订阅者独立接收其订阅之后发布的全部消息，"
            "不同订阅者之间的消费与确认进度完全隔离（A 消费者 ack 不影响 B 消费者仍能收到该消息）。\n"
            "- publish(topic: str, payload: str, now: float | None = None) -> int：向 topic 发布消息（供所有已订阅者消费）返回整数 message_id（消息时间戳记为 now，None 用 time.time()）。\n"
            "- poll(topic: str, consumer: str, now: float | None = None) -> dict | None：为该消费者拉取下一条可投递消息，返回 "
            "`{\"message_id\": int, \"payload\": str, \"delivery_count\": int}`，无消息可拉返回 None。\n"
            "投递与重投规则（now 参数便于测试）：某订阅者视角的消息状态有 未投递 / 投递中未确认(记录 delivery_count 与 last_delivery_ts) / 已确认(ack) / 已死信：\n"
            "1. 未投递过的消息可被 poll 投递，投递后 delivery_count=1、记录 last_delivery_ts=now 并返回（保持 FIFO，优先返回最早的待处理消息）；\n"
            "2. 投递中但未 ack 的消息，若 `now - last_delivery_ts >= ack_timeout`（超时未确认）且 `delivery_count < max_retries`：允许重投，`delivery_count += 1` 并返回；"
            "若未超时不重投该消息（但队列中若还有更靠后未投递的新消息，可选择返回 None 或下一条新消息——建议严格 FIFO 只检查队头未确认消息：队头在投递中未超时则 poll 返回 None；队头转入死信后自动顺延检查下一未确认消息）。\n"
            "3. 当某消息已投递次数达到 max_retries 且再次超时仍未 ack：将其移入死信队列（不再正常投递），并在本次 poll 继续尝试返回后续未确认消息，若无则返回 None。\n"
            "- ack(topic: str, consumer: str, message_id: int) -> bool：确认收到消息。消息存在且属于该消费者已投递未确认集合时标记确认返回 True，否则返回 False。\n"
            "- get_dlq(topic: str) -> list[dict]：返回 topic 死信队列中的消息列表，每项含 `message_id` 与 `payload`（按进入死信先后排序）。"
        ),
        "test_code": dedent(
            '''
            from solution import MessageBroker


            def test_independent_subscribers_and_ack():
                b = MessageBroker(ack_timeout=5.0, max_retries=3)
                b.subscribe("news", "c1")
                b.subscribe("news", "c2")
                mid = b.publish("news", "hello", now=100.0)
                m1 = b.poll("news", "c1", now=101.0)
                assert m1 is not None and m1["message_id"] == mid and m1["payload"] == "hello" and m1["delivery_count"] == 1
                assert b.ack("news", "c1", mid) is True
                # c1 ack 不影响 c2 独立消费
                m2 = b.poll("news", "c2", now=101.5)
                assert m2 is not None and m2["message_id"] == mid
                # c1 已 ack 不再收到该消息
                assert b.poll("news", "c1", now=102.0) is None


            def test_redeliver_on_timeout_and_not_before():
                b = MessageBroker(ack_timeout=5.0, max_retries=3)
                b.subscribe("t", "w")
                mid = b.publish("t", "job1", now=10.0)
                first = b.poll("t", "w", now=10.0)
                assert first["delivery_count"] == 1
                # 未超时不能重复投递
                assert b.poll("t", "w", now=14.9) is None
                # 超时后重投 delivery_count=2
                again = b.poll("t", "w", now=15.0)
                assert again is not None and again["message_id"] == mid and again["delivery_count"] == 2
                assert b.ack("t", "w", mid) is True
                assert b.poll("t", "w", now=100.0) is None


            def test_max_retries_dead_letter():
                b = MessageBroker(ack_timeout=2.0, max_retries=2)
                b.subscribe("dlq_topic", "w")
                mid = b.publish("dlq_topic", "poison", now=0.0)
                assert b.poll("dlq_topic", "w", now=0.0)["delivery_count"] == 1
                assert b.poll("dlq_topic", "w", now=2.1)["delivery_count"] == 2
                # 已达 max_retries=2，再超时进入死信
                assert b.poll("dlq_topic", "w", now=5.0) is None
                dlq = b.get_dlq("dlq_topic")
                assert len(dlq) == 1 and dlq[0]["message_id"] == mid and dlq[0]["payload"] == "poison"
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import time


                class MessageBroker:
                    def __init__(self, ack_timeout: float = 5.0, max_retries: int = 3):
                        self.ack_timeout = float(ack_timeout)
                        self.max_retries = int(max_retries)
                        self._topics: dict[str, list[dict]] = {}
                        self._subs: dict[str, dict[str, int]] = {}
                        self._inflight: dict[tuple[str, str], dict[int, list]] = {}
                        self._acked: dict[tuple[str, str], set[int]] = {}
                        self._dlq: dict[str, list[dict]] = {}
                        self._dlq_ids: set[tuple[str, str]] = set()
                        self._next_mid = 1

                    def _init_topic(self, topic: str) -> None:
                        self._topics.setdefault(topic, [])
                        self._subs.setdefault(topic, {})
                        self._dlq.setdefault(topic, [])

                    def subscribe(self, topic: str, consumer: str) -> None:
                        self._init_topic(topic)
                        # 记录订阅时的消息下标，只消费订阅之后发布的消息
                        self._subs[topic][consumer] = len(self._topics[topic])

                    def publish(self, topic: str, payload: str, now: float | None = None) -> int:
                        self._init_topic(topic)
                        mid = self._next_mid
                        self._next_mid += 1
                        ts = time.time() if now is None else float(now)
                        self._topics[topic].append({"message_id": mid, "payload": payload, "ts": ts})
                        return mid

                    def _start_cursor(self, topic: str, consumer: str) -> int:
                        # Consumers auto-registered on first interaction only if subscribed explicitly; allow auto-subscribe for robustness
                        if consumer not in self._subs[topic]:
                            self.subscribe(topic, consumer)
                        return self._subs[topic][consumer]

                    def poll(self, topic: str, consumer: str, now: float | None = None) -> dict | None:
                        self._init_topic(topic)
                        ts = time.time() if now is None else float(now)
                        start_idx = self._start_cursor(topic, consumer)
                        key = (topic, consumer)
                        inflight = self._inflight.setdefault(key, {})
                        acked = self._acked.setdefault(key, set())
                        msgs = self._topics[topic]
                        for idx in range(start_idx, len(msgs)):
                            msg = msgs[idx]
                            mid = msg["message_id"]
                            if mid in acked:
                                continue
                            st = inflight.get(mid)
                            if st is None:
                                inflight[mid] = [1, ts]
                                return {"message_id": mid, "payload": msg["payload"], "delivery_count": 1}
                            cnt, last_ts = st
                            if ts - last_ts >= self.ack_timeout:
                                if cnt < self.max_retries:
                                    st[0] = cnt + 1
                                    st[1] = ts
                                    return {"message_id": mid, "payload": msg["payload"], "delivery_count": cnt + 1}
                                # Move to DLQ and continue to next unconfirmed message
                                inflight.pop(mid, None)
                                dlq_key = (topic, str(mid))
                                if dlq_key not in self._dlq_ids:
                                    self._dlq_ids.add(dlq_key)
                                    self._dlq[topic].append({"message_id": mid, "payload": msg["payload"]})
                                continue
                            # 队头投递中未超时：按严格队头阻塞策略不重复投递（若后面全是已 ack 或无新消息，直接返回 None；这里查找后续未投递新消息）
                            # 测试要求未超时 poll 返回 None 当无其他新消息；此处继续循环，若无其他可投递消息自然返回 None。
                            continue
                        return None

                    def ack(self, topic: str, consumer: str, message_id: int) -> bool:
                        key = (topic, consumer)
                        inflight = self._inflight.get(key, {})
                        if message_id in inflight:
                            inflight.pop(message_id, None)
                            self._acked.setdefault(key, set()).add(message_id)
                            return True
                        return False

                    def get_dlq(self, topic: str) -> list[dict]:
                        self._init_topic(topic)
                        return list(self._dlq[topic])
                '''
            ).strip(),
            "README.md": "# 进程内消息队列\n\n## 快速开始\nMessageBroker 支持订阅、ack、重投与死信队列。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 300},
            {"type": "schema_tokens", "tokens": ["subscribe", "publish", "poll", "ack"]},
        ],
    },
    # ------------------------------------------------------------------ C04
    {
        "id": "C04",
        "title": "分布式定时任务调度器内核",
        "level": "hard",
        "kind": "module",
        "requirement": "用内存与 SQLite 持久化实现支持 Cron 表达式解析、任务分片租约锁、失败重试与执行日志查询的调度内核",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，提供模块顶层函数与类：\n"
            "1. 顶层函数 next_cron_time(cron_expr: str, after_ts: float) -> float：标准 5 段 Cron（`分 时 日 月 周`），支持 `*`、单个非负整数、以及 `*/n` 步长语法"
            "（不支持逗号列表即可）。时间统一按 UTC 计算（可用 datetime.fromtimestamp(ts, tz=timezone.utc)），返回**严格大于** after_ts 的下一个匹配的整分钟时刻 epoch 秒（秒数为 0）。"
            "示例：`*/15 * * * *` 在 00:00:30 后下一次为 00:15:00；`0 9 * * *` 每天 UTC 09:00:00 触发。非法 Cron 格式抛 ValueError。\n"
            "2. 顶层类 SchedulerCore(db_path: str = ':memory:')（SQLite 存储租约与执行日志）：\n"
            "   - submit_job(job_key: str, cron_expr: str, shard_total: int = 1) -> int：校验 cron_expr 合法后注册任务返回 job_id (int)。\n"
            "   - acquire_lease(job_id: int, shard_id: int, worker_id: str, now: float, lease_seconds: float = 30.0) -> bool："
            "任务分片租约锁：同一 (job_id, shard_id) 在租约未过期（持有到期时刻 > now）时只能由一个 worker 持有；其他 worker 抢锁返回 False；"
            "持有 worker 相同 worker_id 再次获取则续约并返回 True；当前 now 已超过原租约到期时刻（持有者宕机未续约）时，新 worker 可抢到返回 True。到期时刻 = 获取时刻 + lease_seconds。\n"
            "   - release_lease(job_id: int, shard_id: int, worker_id: str) -> None：释放本 worker 持有的租约（非持有者可安全忽略）。\n"
            "   - record_execution(job_id: int, shard_id: int, status: str, ts: float, max_retries: int = 2, backoff_seconds: float = 10.0) -> dict："
            "记录一条执行日志（status 为 'success' 或 'failed'），写入 SQLite 持久化表。计算该 (job_id, shard_id) 自上次 success 或起始以来连续 failed 次数（含本次）："
            "若本次 status=='failed' 且连续失败次数 <= max_retries，返回 {\"log_id\": int, \"retry_scheduled\": True, \"next_retry_ts\": ts + backoff_seconds}；"
            "否则（status=='success' 或超过 max_retries）返回 retry_scheduled=False 且 next_retry_ts=None。调用成功执行日志后连续失败计数重置为 0。\n"
            "   - query_logs(job_id: int, shard_id: int | None = None) -> list[dict]：按记录先后/时间升序返回日志列表，每条含 `job_id`, `shard_id`, `status`, `ts`。"
        ),
        "test_code": dedent(
            '''
            from datetime import datetime, timezone
            from solution import next_cron_time, SchedulerCore


            def epoch(y, mo, d, h, mi, s=0):
                return datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc).timestamp()


            def test_cron_step_and_daily():
                t = epoch(2026, 6, 1, 12, 0, 30)
                assert next_cron_time("*/15 * * * *", t) == epoch(2026, 6, 1, 12, 15, 0)
                t2 = epoch(2026, 6, 1, 9, 0, 0)
                assert next_cron_time("0 9 * * *", t2) == epoch(2026, 6, 2, 9, 0, 0)
                t3 = epoch(2026, 6, 1, 8, 59, 59)
                assert next_cron_time("0 9 * * *", t3) == epoch(2026, 6, 1, 9, 0, 0)


            def test_lease_contention_and_failover_timeout():
                sc = SchedulerCore(":memory:")
                jid = sc.submit_job("report", "*/5 * * * *", shard_total=2)
                assert sc.acquire_lease(jid, 0, "worker-A", now=1000.0, lease_seconds=30.0) is True
                assert sc.acquire_lease(jid, 0, "worker-B", now=1001.0, lease_seconds=30.0) is False
                # 不同分片独立租约
                assert sc.acquire_lease(jid, 1, "worker-B", now=1001.0, lease_seconds=30.0) is True
                # 宕机超时后其他 worker 可接管
                assert sc.acquire_lease(jid, 0, "worker-B", now=1030.0, lease_seconds=30.0) is True
                assert sc.acquire_lease(jid, 0, "worker-A", now=1031.0, lease_seconds=30.0) is False


            def test_failure_retry_and_logs():
                sc = SchedulerCore(":memory:")
                jid = sc.submit_job("clean", "0 * * * *")
                r1 = sc.record_execution(jid, 0, "failed", ts=10.0, max_retries=2, backoff_seconds=5.0)
                r2 = sc.record_execution(jid, 0, "failed", ts=20.0, max_retries=2, backoff_seconds=5.0)
                r3 = sc.record_execution(jid, 0, "failed", ts=30.0, max_retries=2, backoff_seconds=5.0)
                assert r1["retry_scheduled"] is True and r1["next_retry_ts"] == 15.0
                assert r2["retry_scheduled"] is True and r2["next_retry_ts"] == 25.0
                assert r3["retry_scheduled"] is False and r3["next_retry_ts"] is None
                sc.record_execution(jid, 0, "success", ts=40.0)
                logs = sc.query_logs(jid, 0)
                assert len(logs) == 4 and logs[0]["status"] == "failed" and logs[-1]["status"] == "success"
                assert sc.query_logs(jid, 1) == []
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import sqlite3
                import threading
                from datetime import datetime, timedelta, timezone


                def _match_field(expr: str, val: int, lo: int, hi: int) -> bool:
                    if expr == "*":
                        return True
                    if expr.startswith("*/"):
                        step = int(expr[2:])
                        return step > 0 and val % step == 0
                    return int(expr) == val


                def _validate_cron(expr: str) -> list[str]:
                    parts = expr.split()
                    if len(parts) != 5:
                        raise ValueError("cron must have 5 fields")
                    ranges = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
                    for p, (lo, hi) in zip(parts, ranges):
                        if p == "*":
                            continue
                        if p.startswith("*/"):
                            st = p[2:]
                            if not st.isdigit() or not (1 <= int(st) <= hi):
                                raise ValueError("bad cron step")
                        elif not p.isdigit() or not (lo <= int(p) <= hi):
                            raise ValueError("bad cron field")
                    return parts


                def next_cron_time(cron_expr: str, after_ts: float) -> float:
                    parts = _validate_cron(cron_expr)
                    dt = datetime.fromtimestamp(after_ts, tz=timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
                    for _ in range(60 * 24 * 366 * 2):
                        vals = (dt.minute, dt.hour, dt.day, dt.month, (dt.weekday() + 1) % 7)
                        if all(_match_field(p, v, 0, 59) for p, v in zip(parts, vals)):
                            return dt.timestamp()
                        dt += timedelta(minutes=1)
                    raise ValueError("no matching cron time found")


                class SchedulerCore:
                    def __init__(self, db_path: str = ":memory:"):
                        self._lock = threading.Lock()
                        self._conn = sqlite3.connect(db_path, check_same_thread=False)
                        self._conn.row_factory = sqlite3.Row
                        with self._lock, self._conn:
                            self._conn.execute("CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, job_key TEXT, cron TEXT, shard_total INTEGER)")
                            self._conn.execute("CREATE TABLE IF NOT EXISTS leases (job_id INTEGER, shard_id INTEGER, worker_id TEXT, expire_ts REAL, PRIMARY KEY(job_id, shard_id))")
                            self._conn.execute("CREATE TABLE IF NOT EXISTS exec_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, shard_id INTEGER, status TEXT, ts REAL)")

                    def submit_job(self, job_key: str, cron_expr: str, shard_total: int = 1) -> int:
                        _validate_cron(cron_expr)
                        with self._lock, self._conn:
                            cur = self._conn.execute("INSERT INTO jobs (job_key, cron, shard_total) VALUES (?, ?, ?)", (job_key, cron_expr, shard_total))
                            return int(cur.lastrowid)

                    def acquire_lease(self, job_id: int, shard_id: int, worker_id: str, now: float, lease_seconds: float = 30.0) -> bool:
                        with self._lock, self._conn:
                            r = self._conn.execute("SELECT worker_id, expire_ts FROM leases WHERE job_id = ? AND shard_id = ?", (job_id, shard_id)).fetchone()
                            if r is not None and r["expire_ts"] > now and r["worker_id"] != worker_id:
                                return False
                            self._conn.execute(
                                "INSERT INTO leases (job_id, shard_id, worker_id, expire_ts) VALUES (?, ?, ?, ?) "
                                "ON CONFLICT(job_id, shard_id) DO UPDATE SET worker_id = excluded.worker_id, expire_ts = excluded.expire_ts",
                                (job_id, shard_id, worker_id, now + lease_seconds),
                            )
                            return True

                    def release_lease(self, job_id: int, shard_id: int, worker_id: str) -> None:
                        with self._lock, self._conn:
                            self._conn.execute("DELETE FROM leases WHERE job_id = ? AND shard_id = ? AND worker_id = ?", (job_id, shard_id, worker_id))

                    def record_execution(self, job_id: int, shard_id: int, status: str, ts: float, max_retries: int = 2, backoff_seconds: float = 10.0) -> dict:
                        with self._lock, self._conn:
                            cur = self._conn.execute("INSERT INTO exec_logs (job_id, shard_id, status, ts) VALUES (?, ?, ?, ?)", (job_id, shard_id, status, ts))
                            log_id = int(cur.lastrowid)
                            rows = self._conn.execute("SELECT status FROM exec_logs WHERE job_id = ? AND shard_id = ? ORDER BY id DESC", (job_id, shard_id)).fetchall()
                            consec = 0
                            for r in rows:
                                if r["status"] == "failed":
                                    consec += 1
                                else:
                                    break
                            if status == "failed" and consec <= max_retries:
                                return {"log_id": log_id, "retry_scheduled": True, "next_retry_ts": ts + backoff_seconds}
                            return {"log_id": log_id, "retry_scheduled": False, "next_retry_ts": None}

                    def query_logs(self, job_id: int, shard_id: int | None = None) -> list[dict]:
                        with self._lock:
                            if shard_id is None:
                                rows = self._conn.execute("SELECT job_id, shard_id, status, ts FROM exec_logs WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
                            else:
                                rows = self._conn.execute("SELECT job_id, shard_id, status, ts FROM exec_logs WHERE job_id = ? AND shard_id = ? ORDER BY id", (job_id, shard_id)).fetchall()
                        return [dict(r) for r in rows]
                '''
            ).strip(),
            "README.md": "# 定时调度内核\n\n## 快速开始\nnext_cron_time 与 SchedulerCore 支持 Cron、分片租约与失败重试。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 350},
            {"type": "schema_tokens", "tokens": ["leases", "next_cron_time", "acquire_lease", "query_logs"]},
        ],
    },
    # ------------------------------------------------------------------ C05
    {
        "id": "C05",
        "title": "在线商城下单支付退款闭环",
        "level": "hard",
        "kind": "module",
        "requirement": "模拟购物车结算、订单状态机（待支付/已支付/已发货/已完成/退款中/已退款）、第三方支付 Mock 回调幂等与退款库存回补",
        "preferred_role_hints": ["python", "coding", "database"],
        "contract": (
            "交付 solution.py，顶层定义类 MallService()（无参构造）。订单状态字符串固定为："
            "'PENDING_PAYMENT'（待支付）、'PAID'（已支付）、'SHIPPED'（已发货）、'COMPLETED'（已完成）、'REFUNDED'（已退款）（退款中内部可经过 'REFUNDING' 但最终同步返回 REFUNDED）。方法：\n"
            "- add_product(product_id: str, stock: int, price: float) -> None：上架商品。\n"
            "- get_stock(product_id: str) -> int：查询当前可售库存。\n"
            "- checkout(user_id: str, cart_items: list[dict]) -> str：cart_items 元素形如 {\"product_id\": str, \"qty\": int}。校验所有商品存在、库存充足、qty>0 后"
            "原子扣减库存并创建状态为 'PENDING_PAYMENT' 的订单（任一商品库存不足则整单不成交、库存不变并抛 ValueError），返回非空字符串 order_id。\n"
            "- get_order(order_id: str) -> dict：返回含 `order_id`, `status`, `total_amount` (float) 的 dict；不存在抛 ValueError。\n"
            "- pay_callback(order_id: str, idempotency_key: str, success: bool = True) -> dict：第三方支付 Mock 回调，要求幂等。当 success=True 且订单当前为 'PENDING_PAYMENT'："
            "首次处理将状态改为 'PAID'，返回 {\"processed\": True, \"status\": \"PAID\"}。对已是 'PAID'/'SHIPPED'/'REFUNDED' 等非待支付订单再次回调支付成功（无论 idempotency_key 是否相同）："
            "不重复变更状态，返回 {\"processed\": False, \"status\": <当前状态>}。订单不存在抛 ValueError。\n"
            "- ship_order(order_id: str) -> None：仅 'PAID' 可发货转为 'SHIPPED'，其余状态抛 ValueError。\n"
            "- complete_order(order_id: str) -> None：仅 'SHIPPED' 可完成转为 'COMPLETED'，其余状态抛 ValueError。\n"
            "- refund(order_id: str) -> dict：申请并同步完成退款——仅 'PAID' 状态允许直接退款：状态变为 'REFUNDED' 并全额回补该订单所有商品库存，"
            "返回 {\"status\": \"REFUNDED\", \"refund_amount\": <订单金额 float>}。对已发货 'SHIPPED'、'COMPLETED'、未支付 'PENDING_PAYMENT' 或已退款 'REFUNDED' 订单申请退款一律抛 ValueError（已发货禁止直接退款、防重复退款）。"
        ),
        "test_code": dedent(
            '''
            import pytest
            from solution import MallService


            def test_full_flow_and_idempotent_callback():
                m = MallService()
                m.add_product("sku1", 10, 50.0)
                m.add_product("sku2", 5, 20.0)
                oid = m.checkout("u1", [{"product_id": "sku1", "qty": 2}, {"product_id": "sku2", "qty": 1}])
                assert m.get_order(oid)["status"] == "PENDING_PAYMENT"
                assert abs(m.get_order(oid)["total_amount"] - 120.0) < 1e-6
                r1 = m.pay_callback(oid, "cb-key-1", success=True)
                r2 = m.pay_callback(oid, "cb-key-1", success=True)
                r3 = m.pay_callback(oid, "cb-key-different", success=True)
                assert r1["processed"] is True and r1["status"] == "PAID"
                assert r2["processed"] is False and r3["processed"] is False
                assert m.get_order(oid)["status"] == "PAID"
                m.ship_order(oid)
                assert m.get_order(oid)["status"] == "SHIPPED"
                m.complete_order(oid)
                assert m.get_order(oid)["status"] == "COMPLETED"


            def test_shipped_cannot_refund_directly():
                m = MallService()
                m.add_product("s", 5, 30.0)
                oid = m.checkout("u", [{"product_id": "s", "qty": 1}])
                m.pay_callback(oid, "k1")
                m.ship_order(oid)
                with pytest.raises(ValueError):
                    m.refund(oid)
                assert m.get_order(oid)["status"] == "SHIPPED"


            def test_refund_restores_stock_and_no_double_refund():
                m = MallService()
                m.add_product("p", 4, 25.0)
                oid = m.checkout("u", [{"product_id": "p", "qty": 3}])
                assert m.get_stock("p") == 1
                m.pay_callback(oid, "k")
                r = m.refund(oid)
                assert r["status"] == "REFUNDED"
                assert m.get_stock("p") == 4
                with pytest.raises(ValueError):
                    m.refund(oid)
                assert m.get_stock("p") == 4


            def test_atomic_checkout_insufficient_stock():
                m = MallService()
                m.add_product("a", 5, 10.0)
                m.add_product("b", 1, 10.0)
                with pytest.raises(ValueError):
                    m.checkout("u", [{"product_id": "a", "qty": 2}, {"product_id": "b", "qty": 5}])
                assert m.get_stock("a") == 5
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import uuid


                class MallService:
                    def __init__(self):
                        self._products: dict[str, dict] = {}
                        self._orders: dict[str, dict] = {}
                        self._idempotency_keys: set[str] = set()

                    def add_product(self, product_id: str, stock: int, price: float) -> None:
                        self._products[product_id] = {"stock": int(stock), "price": float(price)}

                    def get_stock(self, product_id: str) -> int:
                        return self._products[product_id]["stock"]

                    def checkout(self, user_id: str, cart_items: list[dict]) -> str:
                        if not cart_items:
                            raise ValueError("empty cart")
                        for it in cart_items:
                            p = self._products.get(it["product_id"])
                            if p is None or it["qty"] <= 0 or p["stock"] < it["qty"]:
                                raise ValueError("insufficient stock or invalid item")
                        oid = uuid.uuid4().hex
                        total = 0.0
                        items_copy = []
                        for it in cart_items:
                            p = self._products[it["product_id"]]
                            p["stock"] -= it["qty"]
                            total += p["price"] * it["qty"]
                            items_copy.append({"product_id": it["product_id"], "qty": it["qty"]})
                        self._orders[oid] = {"order_id": oid, "user_id": user_id, "status": "PENDING_PAYMENT", "total_amount": round(total, 2), "items": items_copy}
                        return oid

                    def get_order(self, order_id: str) -> dict:
                        if order_id not in self._orders:
                            raise ValueError("order not found")
                        o = self._orders[order_id]
                        return {"order_id": order_id, "status": o["status"], "total_amount": o["total_amount"]}

                    def pay_callback(self, order_id: str, idempotency_key: str, success: bool = True) -> dict:
                        if order_id not in self._orders:
                            raise ValueError("order not found")
                        o = self._orders[order_id]
                        if idempotency_key in self._idempotency_keys:
                            return {"processed": False, "status": o["status"]}
                        self._idempotency_keys.add(idempotency_key)
                        if success and o["status"] == "PENDING_PAYMENT":
                            o["status"] = "PAID"
                            return {"processed": True, "status": "PAID"}
                        return {"processed": False, "status": o["status"]}

                    def ship_order(self, order_id: str) -> None:
                        o = self._orders[order_id]
                        if o["status"] != "PAID":
                            raise ValueError("only PAID can ship")
                        o["status"] = "SHIPPED"

                    def complete_order(self, order_id: str) -> None:
                        o = self._orders[order_id]
                        if o["status"] != "SHIPPED":
                            raise ValueError("only SHIPPED can complete")
                        o["status"] = "COMPLETED"

                    def refund(self, order_id: str) -> dict:
                        o = self._orders[order_id]
                        if o["status"] != "PAID":
                            raise ValueError("only PAID orders can be refunded directly")
                        o["status"] = "REFUNDING"
                        for it in o["items"]:
                            self._products[it["product_id"]]["stock"] += it["qty"]
                        o["status"] = "REFUNDED"
                        return {"status": "REFUNDED", "refund_amount": o["total_amount"]}
                '''
            ).strip(),
            "README.md": "# 商城交易闭环\n\n## 快速开始\nMallService 支持结算、支付回调、发货与退款。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 300},
            {"type": "schema_tokens", "tokens": ["checkout", "pay_callback", "refund", "REFUNDED"]},
        ],
    },
    # ------------------------------------------------------------------ C06
    {
        "id": "C06",
        "title": "多租户 RBAC 权限系统",
        "level": "hard",
        "kind": "fastapi",
        "requirement": "设计租户、用户、角色、权限四表，实现数据行级租户隔离与接口级权限校验装饰器，跨租户访问返回 403/404",
        "preferred_role_hints": ["api", "security", "database"],
        "contract": (
            "交付 app/main.py 暴露 app（FastAPI + SQLite，内存库须 StaticPool + check_same_thread=False 或临时文件 SQLite）。"
            "数据库中创建名为 tenants、users、roles、permissions 的四张表（可用 SQLAlchemy 或原生 SQL DDL 建表）。"
            "通过请求头 `X-Tenant-ID` 传递租户标识（字符串，如 'tenantA'、'tenantB'），通过请求头 `X-User-Role` 传递角色（'admin' 或 'viewer' 等）。严格实现：\n"
            "1. POST /resources：请求头 X-Tenant-ID（缺失时返回 400 或 422）；JSON {\"name\": str, \"content\": str = \"\"}；"
            "角色权限校验：X-User-Role 为 'viewer' 时返回 HTTP 403（viewer 无创建权限），'admin' 可创建；成功 200/201 返回 JSON 含整数 `id`, `name`, `tenant_id`（等于请求头 X-Tenant-ID）。\n"
            "2. GET /resources：请求头 X-Tenant-ID -> 200 返回**仅属于该租户**的资源列表（JSON 数组）。\n"
            "3. GET /resources/{resource_id}：请求头 X-Tenant-ID -> 本租户资源存在返回 200（含 id, name, content, tenant_id）；"
            "**跨租户访问其他租户的资源必须返回 HTTP 404**（不泄露其他租户数据存在性）；不存在也返回 404。\n"
            "4. PUT /resources/{resource_id}：请求头 X-Tenant-ID，JSON {\"name\": str} -> 仅当资源属于该租户时更新成功返回 200；"
            "跨租户修改返回 404 或 403 且**目标资源数据绝不被篡改**。\n"
            "5. POST /admin/users：接口级权限控制——仅 X-User-Role == 'admin' 可调用（返回 200/201，JSON 传 {\"username\": str}）；"
            "X-User-Role 为 'viewer' 或其他非 admin 值（含缺失）一律返回 HTTP 403。\n"
            "另提供 GET /health（或无需鉴权的健康检查可省略）。README.md 简述 RBAC 与租户隔离说明。"
        ),
        "test_code": dedent(
            '''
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
            '''
        ).strip(),
        "reference": {
            "app/__init__.py": "",
            "app/main.py": dedent(
                '''
                import sqlite3
                import threading
                from fastapi import FastAPI, Header, HTTPException
                from pydantic import BaseModel

                app = FastAPI(title="Multi-tenant RBAC")
                _lock = threading.Lock()
                _conn = sqlite3.connect(":memory:", check_same_thread=False)
                _conn.row_factory = sqlite3.Row
                with _lock, _conn:
                    _conn.execute("CREATE TABLE IF NOT EXISTS tenants (id TEXT PRIMARY KEY)")
                    _conn.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT)")
                    _conn.execute("CREATE TABLE IF NOT EXISTS roles (name TEXT PRIMARY KEY)")
                    _conn.execute("CREATE TABLE IF NOT EXISTS permissions (name TEXT PRIMARY KEY)")
                    _conn.execute("CREATE TABLE IF NOT EXISTS resources (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT, name TEXT, content TEXT)")
                    _conn.executemany("INSERT OR IGNORE INTO roles (name) VALUES (?)", [("admin",), ("viewer",)])


                class ResIn(BaseModel):
                    name: str
                    content: str = ""


                class ResUpdate(BaseModel):
                    name: str


                class UserIn(BaseModel):
                    username: str


                @app.post("/resources")
                def create_res(b: ResIn, x_tenant_id: str = Header(...), x_user_role: str = Header(default="viewer")):
                    if x_user_role != "admin":
                        raise HTTPException(status_code=403, detail="admin required")
                    with _lock, _conn:
                        cur = _conn.execute("INSERT INTO resources (tenant_id, name, content) VALUES (?, ?, ?)", (x_tenant_id, b.name, b.content))
                        _conn.execute("INSERT OR IGNORE INTO tenants (id) VALUES (?)", (x_tenant_id,))
                        return {"id": cur.lastrowid, "name": b.name, "content": b.content, "tenant_id": x_tenant_id}


                @app.get("/resources")
                def list_res(x_tenant_id: str = Header(...)):
                    with _lock:
                        rows = _conn.execute("SELECT * FROM resources WHERE tenant_id = ? ORDER BY id", (x_tenant_id,)).fetchall()
                    return [dict(r) for r in rows]


                @app.get("/resources/{resource_id}")
                def get_res(resource_id: int, x_tenant_id: str = Header(...)):
                    with _lock:
                        r = _conn.execute("SELECT * FROM resources WHERE id = ? AND tenant_id = ?", (resource_id, x_tenant_id)).fetchone()
                    if r is None:
                        raise HTTPException(status_code=404, detail="not found")
                    return dict(r)


                @app.put("/resources/{resource_id}")
                def update_res(resource_id: int, b: ResUpdate, x_tenant_id: str = Header(...)):
                    with _lock, _conn:
                        r = _conn.execute("SELECT * FROM resources WHERE id = ? AND tenant_id = ?", (resource_id, x_tenant_id)).fetchone()
                        if r is None:
                            raise HTTPException(status_code=404, detail="not found")
                        _conn.execute("UPDATE resources SET name = ? WHERE id = ?", (b.name, resource_id))
                        return {"id": resource_id, "name": b.name, "content": r["content"], "tenant_id": x_tenant_id}


                @app.post("/admin/users")
                def admin_create_user(b: UserIn, x_user_role: str = Header(default="viewer")):
                    if x_user_role != "admin":
                        raise HTTPException(status_code=403, detail="admin role required")
                    with _lock, _conn:
                        cur = _conn.execute("INSERT INTO users (username) VALUES (?)", (b.username,))
                        return {"id": cur.lastrowid, "username": b.username}
                '''
            ).strip(),
            "README.md": "# 多租户 RBAC\n\n## 启动\nuvicorn app.main:app\n\n## 说明\n基于 X-Tenant-ID 行级隔离与 X-User-Role 权限校验。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "app/main.py", "min_bytes": 300},
            {
                "type": "openapi_paths",
                "name": "OpenAPI 声明资源与管理接口",
                "routes": [["POST", "/resources"], ["GET", "/resources"], ["POST", "/admin/users"]],
            },
            {"type": "schema_tokens", "name": "四张 RBAC 基础表", "tokens": ["tenants", "users", "roles", "permissions"]},
        ],
    },
    # ------------------------------------------------------------------ C07
    {
        "id": "C07",
        "title": "API 网关核心中间件",
        "level": "hard",
        "kind": "fastapi",
        "requirement": "实现支持路由转发映射、JWT/Token 鉴权中间件、按路由维度限流、请求日志落盘与请求耗时响应头的网关核心",
        "preferred_role_hints": ["api", "python", "architecture"],
        "contract": (
            "交付 app/main.py 暴露 app（FastAPI）。网关路由请用装饰器显式声明后端模拟业务接口：`@app.get(\"/api/hello\")`（返回 JSON `{\"msg\": \"hello\"}`）与 "
            "`@app.get(\"/api/orders\")`（返回 JSON `{\"orders\": []}`）。另显式声明免鉴权的 `@app.get(\"/health\")`（返回 {\"status\": \"ok\"}）、"
            "`@app.post(\"/gw/config\")` 与 `@app.get(\"/gw/logs\")`（/gw/config 与 /gw/logs 均不受鉴权限制）。\n"
            "通过 FastAPI 中间件（@app.middleware('http') 或 BaseHTTPMiddleware）统一实现以下网关规则：\n"
            "1. 鉴权：所有以 `/api/` 开头的路径必须携带请求头 `Authorization: Bearer <token>`，且 `<token>` 在当前有效 token 列表内（默认有效列表 `[\"demo-token\"]`）。"
            "缺失 Authorization、格式错误或 token 无效一律返回 HTTP 401。\n"
            "2. 按路由维度限流：对通过鉴权的 `/api/` 请求按**路由 path**（request.url.path，不含查询串）做滑动窗口限流；"
            "在窗口 `rate_window_sec` 秒内某 path 已放行请求数 >= `rate_limit` 时返回 HTTP 429。默认 rate_limit=1000, rate_window_sec=60。"
            "`POST /gw/config` 接收 JSON {\"valid_tokens\": list[str] | None, \"rate_limit\": int | None, \"rate_window_sec\": float | None}（支持部分字段更新，未传字段保持原值），"
            "更新配置时重置限流窗口计数器并返回 200。\n"
            "3. 路由映射：鉴权通过但未匹配的 `/api/...` 路径返回 HTTP 404。\n"
            "4. 耗时响应头：中间件为所有请求（含 200/401/404/429）的响应添加非空响应头 `X-Response-Time`（字符串毫秒耗时）。\n"
            "5. 请求日志：中间件将请求记录到内存或 SQLite 日志表；`GET /gw/logs` 返回 JSON 数组，每条含 `path` (str) 与 `status_code` (int) 字段。"
        ),
        "test_code": dedent(
            '''
            import pytest
            from fastapi.testclient import TestClient
            from app.main import app


            @pytest.fixture()
            def client():
                with TestClient(app) as c:
                    c.post("/gw/config", json={"valid_tokens": ["demo-token"], "rate_limit": 1000, "rate_window_sec": 60})
                    yield c


            def test_no_token_401_and_bad_token_401(client):
                r = client.get("/api/hello")
                assert r.status_code == 401 and r.headers.get("x-response-time")
                bad = client.get("/api/hello", headers={"Authorization": "Bearer wrong-token"})
                assert bad.status_code == 401


            def test_normal_proxy_and_unknown_route_404(client):
                r = client.get("/api/hello", headers={"Authorization": "Bearer demo-token"})
                assert r.status_code == 200 and r.json()["msg"] == "hello"
                assert r.headers.get("x-response-time")
                nf = client.get("/api/not-exist-xyz", headers={"Authorization": "Bearer demo-token"})
                assert nf.status_code == 404


            def test_route_rate_limit_429(client):
                client.post("/gw/config", json={"rate_limit": 3, "rate_window_sec": 60})
                hdr = {"Authorization": "Bearer demo-token"}
                codes = [client.get("/api/orders", headers=hdr).status_code for _ in range(4)]
                assert codes == [200, 200, 200, 429], codes


            def test_request_logs_recorded(client):
                hdr = {"Authorization": "Bearer demo-token"}
                client.get("/api/hello", headers=hdr)
                logs = client.get("/gw/logs").json()
                assert isinstance(logs, list) and len(logs) > 0
                assert any(l.get("path") == "/api/hello" and l.get("status_code") == 200 for l in logs)
            '''
        ).strip(),
        "reference": {
            "app/__init__.py": "",
            "app/main.py": dedent(
                '''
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
                '''
            ).strip(),
            "README.md": "# API 网关中间件\n\n## 启动\nuvicorn app.main:app\n\n## 接口\n/api/hello /api/orders /gw/config /gw/logs\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "app/main.py", "min_bytes": 350},
            {
                "type": "openapi_paths",
                "name": "OpenAPI 显式声明网关后端与健康路由",
                "routes": [["GET", "/api/hello"], ["GET", "/api/orders"], ["GET", "/health"], ["POST", "/gw/config"], ["GET", "/gw/logs"]],
            },
            {
                "type": "regex",
                "name": "网关中间件与耗时响应头",
                "pattern": r"X-Response-Time|middleware",
                "must": True,
            },
        ],
    },
    # ------------------------------------------------------------------ C08
    {
        "id": "C08",
        "title": "实时排行榜与积分结算",
        "level": "hard",
        "kind": "module",
        "requirement": "实现基于有序跳表或堆的高并发积分排行榜（支持分数相同时按先达到者排前）、Top-K 查询与结算快照",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 Leaderboard()（无参构造，内部用 threading.Lock 保证线程安全）。方法：\n"
            "- update_score(user_id: str, delta: float, ts: float | None = None) -> float：给用户增加 delta 分（delta 可为负），返回用户最新积分（数值）。"
            "记录用户**达到当前分数的时间**：每次积分发生变化（新分数 != 旧分数）时更新 reached_ts 为 ts（ts 为 None 用 time.time()）；新用户首次以非零分注册同理记录 ts。"
            "同分排名规则：积分相同时，reached_ts 更早（先达到该分数）者排前；reached_ts 也相同时按 user_id 字符串字典序升序排前。\n"
            "- top_k(k: int) -> list[tuple[str, float]]：返回积分前 k 名的二元组列表 `[(user_id, score), ...]`（k<=0 返回 []，不足 k 人返回全部），严格按上述排序。\n"
            "- rank(user_id: str) -> int | None：返回该用户从 1 开始的排名（第 1 名为 1），用户不存在返回 None。\n"
            "- snapshot() -> dict：生成不可变结算快照——返回一个**独立深拷贝的普通 dict `{user_id: score}`**，后续调用 update_score 绝不影响已返回的快照内容。\n"
            "排序与排名必须严格一致（top_k 中第 i 个元素的 rank 即为 i+1）。"
        ),
        "test_code": dedent(
            '''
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
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import threading
                import time


                class Leaderboard:
                    def __init__(self):
                        self._lock = threading.Lock()
                        self._scores: dict[str, float] = {}
                        self._reached: dict[str, float] = {}

                    def update_score(self, user_id: str, delta: float, ts: float | None = None) -> float:
                        t = time.time() if ts is None else float(ts)
                        with self._lock:
                            old = self._scores.get(user_id, 0.0)
                            new = old + delta
                            self._scores[user_id] = new
                            if user_id not in self._reached or new != old:
                                self._reached[user_id] = t
                            return new

                    def _sorted(self) -> list[tuple[str, float]]:
                        items = list(self._scores.items())
                        items.sort(key=lambda kv: (-kv[1], self._reached[kv[0]], kv[0]))
                        return items

                    def top_k(self, k: int) -> list[tuple[str, float]]:
                        if k <= 0:
                            return []
                        with self._lock:
                            return self._sorted()[:k]

                    def rank(self, user_id: str) -> int | None:
                        with self._lock:
                            for i, (uid, _s) in enumerate(self._sorted(), start=1):
                                if uid == user_id:
                                    return i
                            return None

                    def snapshot(self) -> dict:
                        with self._lock:
                            return dict(self._scores)
                '''
            ).strip(),
            "README.md": "# 实时排行榜\n\n## 快速开始\nLeaderboard 支持 update_score、top_k、rank 与 snapshot。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 180},
            {
                "type": "regex",
                "name": "线程安全锁保护",
                "pattern": r"\bLock\b|RLock",
                "must": True,
            },
            {"type": "schema_tokens", "tokens": ["update_score", "top_k", "snapshot"]},
        ],
    },
    # ------------------------------------------------------------------ C09
    {
        "id": "C09",
        "title": "大文件分片上传与合并服务",
        "level": "hard",
        "kind": "module",
        "requirement": "实现文件分片初始化（分配 upload_id）、单片上传校验 MD5、断点续传（已传分片查询）、全部分片合并与秒传检查",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 MultipartUploadManager(storage_dir: str)（构造传入本地存储根目录，自动 mkdir(parents=True, exist_ok=True)；"
            "测试会用 pytest 的 tmp_path 目录构造，不得在模块 import 时写固定路径）。**分片下标 chunk_index 从 0 开始**，范围 0..total_chunks-1。方法：\n"
            "- init_upload(file_name: str, total_chunks: int, file_md5: str | None = None) -> str：创建上传任务返回字符串 upload_id；total_chunks <= 0 抛 ValueError。"
            "若 file_md5 非 None 且服务端 storage_dir 中已有此前合并完成且 MD5 相同的文件记录（或同目录下存在对应的完成文件），本次上传支持**秒传**："
            "is_instant_upload(upload_id) 返回 True，且无需上传任何分片即可调用 complete_upload 直接返回完整 bytes。\n"
            "- upload_chunk(upload_id: str, chunk_index: int, data: bytes, expected_md5: str | None = None) -> str：上传指定分片。"
            "upload_id 不存在或 chunk_index 越界（<0 或 >= total_chunks）抛 ValueError；data 必须为 bytes。"
            "若 expected_md5 非 None 且不等于 `hashlib.md5(data).hexdigest()`：抛 ValueError，**且不得把该分片记入已上传列表**。"
            "成功将分片写入磁盘持久化（支持断点续传与重复上传同下标覆盖、乱序上传），返回该分片的 md5 hex 字符串（小写）。\n"
            "- list_uploaded_chunks(upload_id: str) -> list[int]：返回该任务已成功上传的分片下标升序列表（整数）。\n"
            "- is_instant_upload(upload_id: str) -> bool：该任务是否满足秒传（已在服务端匹配到完整文件）。\n"
            "- complete_upload(upload_id: str) -> bytes：若非秒传且未收齐全部 total_chunks 个分片（缺 1 个也不行），抛 ValueError 且异常文本 `str(e)` 中必须包含某个缺失分片号数字（如缺下标 2 则包含 `\"2\"`）；"
            "收齐后严格按分片下标 0..N-1 顺序拼接返回完整 `bytes`（二进制任意字节原样保留），并将合并后的完整内容缓存到 storage_dir 供相同 file_md5 的后续任务秒传。upload_id 不存在抛 ValueError。"
        ),
        "test_code": dedent(
            '''
            import hashlib
            import os
            import pytest
            from solution import MultipartUploadManager


            def test_out_of_order_merge_binary_exact(tmp_path):
                mgr = MultipartUploadManager(str(tmp_path))
                chunks = [bytes([i]) * (500 + i) + os.urandom(37) for i in range(5)]
                whole = b"".join(chunks)
                uid = mgr.init_upload("bin.dat", 5, hashlib.md5(whole).hexdigest())
                assert mgr.is_instant_upload(uid) is False
                # 乱序上传 [3, 0, 4, 1, 2]
                for idx in (3, 0, 4, 1):
                    got_md5 = mgr.upload_chunk(uid, idx, chunks[idx])
                    assert got_md5 == hashlib.md5(chunks[idx]).hexdigest()
                assert mgr.list_uploaded_chunks(uid) == [0, 1, 3, 4]
                # 缺下标 2，complete 报错且消息含 "2"
                with pytest.raises(ValueError) as ei:
                    mgr.complete_upload(uid)
                assert "2" in str(ei.value)
                mgr.upload_chunk(uid, 2, chunks[2])
                assert mgr.list_uploaded_chunks(uid) == [0, 1, 2, 3, 4]
                assert mgr.complete_upload(uid) == whole


            def test_md5_mismatch_rejected_and_bounds(tmp_path):
                mgr = MultipartUploadManager(str(tmp_path))
                uid = mgr.init_upload("f.bin", 3)
                with pytest.raises(ValueError):
                    mgr.upload_chunk(uid, 0, b"abc", expected_md5="0" * 32)
                assert mgr.list_uploaded_chunks(uid) == []
                with pytest.raises(ValueError):
                    mgr.upload_chunk(uid, 5, b"abc")
                # 重复上传覆盖幂等
                mgr.upload_chunk(uid, 0, b"aa")
                mgr.upload_chunk(uid, 0, b"ab")
                assert mgr.list_uploaded_chunks(uid) == [0]


            def test_instant_upload_second_time(tmp_path):
                mgr = MultipartUploadManager(str(tmp_path))
                payload = b"Hello instant-upload payload" * 50
                md5_all = hashlib.md5(payload).hexdigest()
                half = len(payload) // 2
                u1 = mgr.init_upload("part", 2, md5_all)
                mgr.upload_chunk(u1, 1, payload[half:])
                mgr.upload_chunk(u1, 0, payload[:half])
                assert mgr.complete_upload(u1) == payload
                # 第二次初始化相同 MD5 -> 秒传
                u2 = mgr.init_upload("part_copy", 2, md5_all)
                assert mgr.is_instant_upload(u2) is True
                assert mgr.complete_upload(u2) == payload
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import hashlib
                from pathlib import Path


                class MultipartUploadManager:
                    def __init__(self, storage_dir: str):
                        self.root = Path(storage_dir)
                        self.root.mkdir(parents=True, exist_ok=True)
                        self._tasks: dict[str, dict] = {}
                        self._completed_md5: dict[str, Path] = {}
                        self._counter = 0

                    def init_upload(self, file_name: str, total_chunks: int, file_md5: str | None = None) -> str:
                        if total_chunks <= 0:
                            raise ValueError("total_chunks must be positive")
                        self._counter += 1
                        uid = f"upload_{self._counter}"
                        tdir = self.root / uid
                        tdir.mkdir(parents=True, exist_ok=True)
                        instant_file = self._completed_md5.get(file_md5) if file_md5 else None
                        self._tasks[uid] = {"dir": tdir, "n": total_chunks, "md5": file_md5, "instant_file": instant_file}
                        return uid

                    def _task(self, uid: str) -> dict:
                        t = self._tasks.get(uid)
                        if t is None:
                            raise ValueError("upload_id not found")
                        return t

                    def is_instant_upload(self, upload_id: str) -> bool:
                        return self._task(upload_id)["instant_file"] is not None

                    def upload_chunk(self, upload_id: str, chunk_index: int, data: bytes, expected_md5: str | None = None) -> str:
                        t = self._task(upload_id)
                        if not (0 <= chunk_index < t["n"]):
                            raise ValueError("chunk_index out of range")
                        actual = hashlib.md5(data).hexdigest()
                        if expected_md5 is not None and actual != expected_md5.lower():
                            raise ValueError("chunk md5 mismatch")
                        (t["dir"] / f"{chunk_index}.part").write_bytes(data)
                        return actual

                    def list_uploaded_chunks(self, upload_id: str) -> list[int]:
                        t = self._task(upload_id)
                        out = []
                        for p in t["dir"].glob("*.part"):
                            out.append(int(p.stem))
                        return sorted(out)

                    def complete_upload(self, upload_id: str) -> bytes:
                        t = self._task(upload_id)
                        if t["instant_file"] is not None and t["instant_file"].exists():
                            return t["instant_file"].read_bytes()
                        missing = [i for i in range(t["n"]) if not (t["dir"] / f"{i}.part").exists()]
                        if missing:
                            raise ValueError(f"missing chunk indices: {missing}")
                        data = b"".join((t["dir"] / f"{i}.part").read_bytes() for i in range(t["n"]))
                        out_path = t["dir"] / "merged.bin"
                        out_path.write_bytes(data)
                        md5_all = t["md5"] or hashlib.md5(data).hexdigest()
                        self._completed_md5[md5_all] = out_path
                        t["instant_file"] = out_path
                        return data
                '''
            ).strip(),
            "README.md": "# 分片上传合并\n\n## 快速开始\nMultipartUploadManager 支持分片、MD5 校验与秒传。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 300},
            {"type": "schema_tokens", "tokens": ["init_upload", "upload_chunk", "complete_upload", "md5"]},
        ],
    },
    # ------------------------------------------------------------------ C10
    {
        "id": "C10",
        "title": "订单—库存—通知 Saga 协同",
        "level": "hard",
        "kind": "module",
        "requirement": "模拟微服务下订单创建、库存预占、积分扣减三步 Saga 流程，任一步失败触发已执行步骤的逆向补偿（释放库存/退回积分）",
        "preferred_role_hints": ["python", "coding", "architecture"],
        "contract": (
            "交付 solution.py，顶层定义类 SagaCoordinator(order_client=None, inventory_client=None, points_client=None)。"
            "支持通过构造函数注入三个客户端对象（若不传则内部提供简单的内存默认实现）。客户端方法协议如下（测试会注入自己的 Python 记录型客户端对象验证调用顺序与参数）：\n"
            "1) order_client: `create_order(order_id: str, user_id: str, amount: float) -> None`、`cancel_order(order_id: str) -> None`\n"
            "2) inventory_client: `reserve(order_id: str, sku: str, qty: int) -> None`（库存不足抛 ValueError）、`release(order_id: str, sku: str, qty: int) -> None`\n"
            "3) points_client: `deduct(user_id: str, points: int, order_id: str) -> None`（积分异常时抛 RuntimeError 或 ValueError）、`refund(user_id: str, points: int, order_id: str) -> None`\n\n"
            "主方法 `execute_order(order_req: dict) -> dict`：order_req 含键 `order_id` (str)、`user_id` (str)、`sku` (str)、`qty` (int)、`amount` (float)、`points` (int)。"
            "严格按顺序执行三步正向调用：① `order_client.create_order(order_id, user_id, amount)` → ② `inventory_client.reserve(order_id, sku, qty)` → "
            "③ `points_client.deduct(user_id, points, order_id)`。\n"
            "- 全部成功：返回 `{\"order_id\": order_id, \"status\": \"COMPLETED\"}`，不记录补偿日志。\n"
            "- 任一步抛异常（Exception 子类）时，按**逆序**对已执行成功的步骤做补偿（只补偿已成功执行的步骤，未成功执行的步骤不调用其补偿动作！）：\n"
            "  * 若第 3 步积分扣减失败（前 2 步已成功）：先调用 `inventory_client.release(order_id, sku, qty)` 释放预占库存，再调用 `order_client.cancel_order(order_id)` 取消订单；\n"
            "  * 若第 2 步库存预占失败（仅第 1 步成功）：只调用 `order_client.cancel_order(order_id)`（库存未预占成功，不调 release）；\n"
            "  * 若第 1 步订单创建失败：不做任何补偿调用。\n"
            "  每执行一个补偿动作都往补偿日志里追加一条 dict（字段 `order_id`、固定动作名 `action`、`timestamp`），其中 `action` 取值固定为："
            "`'cancel_order'`（取消订单补偿）、`'release_stock'`（释放库存补偿）、`'refund_points'`（退积分补偿，若实现了积分逆序补偿可使用）。"
            "补偿完成后 `execute_order` 返回 `{\"order_id\": order_id, \"status\": \"COMPENSATED\", \"error\": <错误摘要字符串>}`（不要向上抛异常导致主流程崩溃）。\n"
            "- `query_compensation_logs(self) -> list[dict]`：返回全部已发生的补偿日志列表（按发生顺序，含上述 `action` 与 `order_id`）。"
        ),
        "test_code": dedent(
            '''
            class FakeOrder:
                def __init__(self):
                    self.calls = []
                    self.cancelled = []

                def create_order(self, order_id, user_id, amount):
                    self.calls.append("create")
                    self.created = order_id

                def cancel_order(self, order_id):
                    self.calls.append("cancel")
                    self.cancelled.append(order_id)


            class FakeInv:
                def __init__(self, fail=False):
                    self.fail = fail
                    self.released = []
                    self.calls = []

                def reserve(self, order_id, sku, qty):
                    self.calls.append("reserve")
                    if self.fail:
                        raise ValueError("库存不足")

                def release(self, order_id, sku, qty):
                    self.calls.append("release")
                    self.released.append(order_id)


            class FakePoints:
                def __init__(self, fail=False):
                    self.fail = fail

                def deduct(self, user_id, points, order_id):
                    if self.fail:
                        raise RuntimeError("积分服务异常")
                    self.deducted = points

                def refund(self, user_id, points, order_id):
                    pass


            def req():
                return {"order_id": "ORD-1", "user_id": "U1", "sku": "SKU-A", "qty": 2, "amount": 199.0, "points": 50}


            def test_all_success():
                from solution import SagaCoordinator
                o, inv, p = FakeOrder(), FakeInv(), FakePoints()
                c = SagaCoordinator(order_client=o, inventory_client=inv, points_client=p)
                r = c.execute_order(req())
                assert r["status"] == "COMPLETED"
                assert o.calls == ["create"] and inv.released == []
                assert c.query_compensation_logs() == []


            def test_inventory_insufficient_no_dirty_write():
                from solution import SagaCoordinator
                o, inv, p = FakeOrder(), FakeInv(fail=True), FakePoints()
                c = SagaCoordinator(order_client=o, inventory_client=inv, points_client=p)
                r = c.execute_order(req())
                assert r["status"] == "COMPENSATED"
                assert o.cancelled == ["ORD-1"]
                assert inv.released == [], "inventory reserve failed so release must NOT be called"
                logs = c.query_compensation_logs()
                assert len(logs) >= 1 and logs[0]["action"] == "cancel_order"


            def test_points_failure_releases_reserved_stock_in_reverse_order():
                from solution import SagaCoordinator
                o, inv, p = FakeOrder(), FakeInv(fail=False), FakePoints(fail=True)
                c = SagaCoordinator(order_client=o, inventory_client=inv, points_client=p)
                r = c.execute_order(req())
                assert r["status"] == "COMPENSATED"
                assert inv.released == ["ORD-1"], "reserved stock must be released on points failure"
                assert o.cancelled == ["ORD-1"]
                actions = [x["action"] for x in c.query_compensation_logs()]
                assert "release_stock" in actions and "cancel_order" in actions
                assert actions.index("release_stock") < actions.index("cancel_order")
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import time


                class _DefaultOrder:
                    def __init__(self):
                        self.orders = {}

                    def create_order(self, order_id, user_id, amount):
                        self.orders[order_id] = {"user_id": user_id, "amount": amount, "cancelled": False}

                    def cancel_order(self, order_id):
                        if order_id in self.orders:
                            self.orders[order_id]["cancelled"] = True


                class _DefaultInv:
                    def __init__(self):
                        self.reserved = {}

                    def reserve(self, order_id, sku, qty):
                        self.reserved[order_id] = (sku, qty)

                    def release(self, order_id, sku, qty):
                        self.reserved.pop(order_id, None)


                class _DefaultPoints:
                    def __init__(self):
                        self.deducted = {}

                    def deduct(self, user_id, points, order_id):
                        self.deducted[order_id] = (user_id, points)

                    def refund(self, user_id, points, order_id):
                        self.deducted.pop(order_id, None)


                class SagaCoordinator:
                    def __init__(self, order_client=None, inventory_client=None, points_client=None):
                        self.order_client = order_client or _DefaultOrder()
                        self.inventory_client = inventory_client or _DefaultInv()
                        self.points_client = points_client or _DefaultPoints()
                        self._logs: list[dict] = []

                    def _log_comp(self, order_id: str, action: str) -> None:
                        self._logs.append({"order_id": order_id, "action": action, "timestamp": time.time()})

                    def execute_order(self, order_req: dict) -> dict:
                        oid = order_req["order_id"]
                        uid = order_req["user_id"]
                        sku = order_req["sku"]
                        qty = order_req["qty"]
                        amount = order_req["amount"]
                        pts = order_req["points"]
                        step1 = False
                        step2 = False
                        try:
                            self.order_client.create_order(oid, uid, amount)
                            step1 = True
                            self.inventory_client.reserve(oid, sku, qty)
                            step2 = True
                            self.points_client.deduct(uid, pts, oid)
                            return {"order_id": oid, "status": "COMPLETED"}
                        except Exception as exc:
                            if step2:
                                try:
                                    self.inventory_client.release(oid, sku, qty)
                                    self._log_comp(oid, "release_stock")
                                except Exception:
                                    pass
                            if step1:
                                try:
                                    self.order_client.cancel_order(oid)
                                    self._log_comp(oid, "cancel_order")
                                except Exception:
                                    pass
                            return {"order_id": oid, "status": "COMPENSATED", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}

                    def query_compensation_logs(self) -> list[dict]:
                        return list(self._logs)
                '''
            ).strip(),
            "README.md": "# Saga 协同补偿\n\n## 快速开始\nSagaCoordinator 支持三步 Saga 与逆向补偿日志。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 350},
            {"type": "schema_tokens", "tokens": ["SagaCoordinator", "execute_order", "query_compensation_logs"]},
        ],
    },
]
