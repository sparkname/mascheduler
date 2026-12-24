"""Sealed case specs S01-S10 (easy single-module tasks, §9.3)."""
from __future__ import annotations

from textwrap import dedent

EASY_CASES: list[dict] = [
    # ------------------------------------------------------------------ S01
    {
        "id": "S01",
        "title": "滑动窗口限流器",
        "level": "easy",
        "kind": "module",
        "requirement": "实现线程安全的内存滑动窗口限流器，支持自定义窗口秒数与最大请求数，提供 allow(key) 接口",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 SlidingWindowRateLimiter(window_seconds: float, max_requests: int)。"
            "方法签名：allow(self, key: str, now: float | None = None) -> bool（now 为 None 时用 time.time()）。"
            "窗口采用左开右闭区间 (now - window_seconds, now]：时间戳恰好等于 now - window_seconds 的历史请求视为已过期并淘汰，不计入窗口；"
            "当前请求到来前若窗口内已有请求数 >= max_requests 则拒绝返回 False（且不记录本次），否则记录本次时间戳返回 True。"
            "key 之间计数完全隔离。内部必须使用 threading.Lock（或 RLock）保证多线程并发安全，禁止模块级全局可变列表。"
            "窗口边界规则：now - window_seconds 整点时刻恰好过期（例如 window=10 时 t=0 的请求在 now=10 时已不计入，now=9.999 时仍计入）。"
        ),
        "test_code": dedent(
            '''
            from concurrent.futures import ThreadPoolExecutor
            from solution import SlidingWindowRateLimiter


            def test_basic_threshold_and_reset():
                lim = SlidingWindowRateLimiter(10, 3)
                assert lim.allow("u1", now=100.0) is True
                assert lim.allow("u1", now=101.0) is True
                assert lim.allow("u1", now=102.0) is True
                assert lim.allow("u1", now=103.0) is False
                assert lim.allow("u1", now=109.999) is False
                # t=100.0 的请求在 now=110.0 恰好离开 (now-10, now] 窗口
                assert lim.allow("u1", now=110.0) is True


            def test_left_open_right_closed_boundary():
                lim = SlidingWindowRateLimiter(10, 1)
                assert lim.allow("k", now=0.0) is True
                assert lim.allow("k", now=10.0) is True
                lim2 = SlidingWindowRateLimiter(10, 1)
                assert lim2.allow("k", now=0.0) is True
                assert lim2.allow("k", now=9.999) is False


            def test_key_isolation_and_default_clock():
                lim = SlidingWindowRateLimiter(60, 1)
                assert lim.allow("a") is True
                assert lim.allow("a") is False
                assert lim.allow("b") is True


            def test_out_of_order_and_zero_requests():
                lim = SlidingWindowRateLimiter(10, 2)
                assert lim.allow("z", now=50) is True
                assert lim.allow("z", now=52) is True
                assert lim.allow("z", now=55) is False


            def test_concurrent_thread_safety():
                lim = SlidingWindowRateLimiter(100, 25)
                with ThreadPoolExecutor(max_workers=10) as ex:
                    results = list(ex.map(lambda _: lim.allow("shared"), range(200)))
                assert sum(1 for r in results if r is True) == 25
                assert lim.allow("other") is True
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import threading
                import time
                from collections import defaultdict, deque


                class SlidingWindowRateLimiter:
                    def __init__(self, window_seconds: float, max_requests: int):
                        if window_seconds <= 0 or max_requests <= 0:
                            raise ValueError("window_seconds and max_requests must be positive")
                        self.window_seconds = float(window_seconds)
                        self.max_requests = int(max_requests)
                        self._buckets = defaultdict(deque)
                        self._lock = threading.Lock()

                    def allow(self, key: str, now: float | None = None) -> bool:
                        ts = time.time() if now is None else float(now)
                        cutoff = ts - self.window_seconds
                        with self._lock:
                            dq = self._buckets[key]
                            while dq and dq[0] <= cutoff:
                                dq.popleft()
                            if len(dq) >= self.max_requests:
                                return False
                            dq.append(ts)
                            return True
                '''
            ).strip(),
            "README.md": "# 滑动窗口限流器\n\n## 快速开始\n导入 solution.py 中的 SlidingWindowRateLimiter 即可运行。\n\n## 功能说明\n提供基于内存滑动窗口的限流功能。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 100},
            {
                "type": "regex",
                "name": "使用线程锁保证并发安全",
                "pattern": r"\b(Lock|RLock)\s*\(",
                "must": True,
            },
        ],
    },
    # ------------------------------------------------------------------ S02
    {
        "id": "S02",
        "title": "通用 LRU 缓存",
        "level": "easy",
        "kind": "module",
        "requirement": "实现容量受限的 LRU 缓存类，支持 get、put、delete 与过期 TTL，要求 O(1) 复杂度",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 LRUCache(capacity: int)。"
            "方法签名：get(self, key, default=None)、put(self, key, value, ttl=None) -> None、"
            "delete(self, key) -> bool、__len__(self) -> int。键为可哈希类型。"
            "get 命中且未过期时返回 value 并将该键刷新为最近使用（most recently used）；未命中或已过期时返回 default（过期键顺带清理）。"
            "put 插入或覆盖已有键的值与 TTL（重复 put 也刷新热度），当键数超过 capacity 时淘汰最久未使用（LRU）的键；capacity<=0 时抛 ValueError。"
            "ttl 为秒数（float），None 表示永不过期；自 put 时刻起经过 ttl 秒后过期（用 time.monotonic() 计时，测试用 ttl=0.05 并 sleep 0.08 验证）。"
            "delete 删除指定键，键存在（无论是否过期）时删除并返回 True，不存在返回 False；__len__ 返回当前未过期的键数量。"
            "get/put 必须为 O(1) 复杂度：内部使用 collections.OrderedDict 或双向链表+哈希表，禁止 O(n) 线性扫描。"
        ),
        "test_code": dedent(
            '''
            import time
            from solution import LRUCache


            def test_lru_eviction_order():
                c = LRUCache(2)
                c.put("a", 1)
                c.put("b", 2)
                c.put("c", 3)
                assert c.get("a") is None
                assert c.get("b") == 2
                assert c.get("c") == 3


            def test_get_refreshes_recency_and_default():
                c = LRUCache(2)
                c.put(1, "one")
                c.put(2, "two")
                assert c.get(1) == "one"
                c.put(3, "three")
                assert c.get(2, default=-1) == -1
                assert c.get(1) == "one"
                assert c.get(3) == "three"


            def test_put_update_and_delete():
                c = LRUCache(3)
                assert c.delete("missing") is False
                c.put("x", 10)
                c.put("x", 20, ttl=None)
                assert c.get("x") == 20
                assert len(c) == 1
                assert c.delete("x") is True
                assert c.get("x", "gone") == "gone"
                assert len(c) == 0


            def test_ttl_expiry_and_non_expiry():
                c = LRUCache(5)
                c.put("short", "v", ttl=0.05)
                c.put("forever", "v2", ttl=None)
                assert c.get("short") == "v"
                time.sleep(0.08)
                assert c.get("short", "expired") == "expired"
                assert c.get("forever") == "v2"
                assert len(c) == 1


            def test_invalid_capacity():
                for bad in (0, -1):
                    try:
                        LRUCache(bad)
                        raise AssertionError("expected ValueError for non-positive capacity")
                    except ValueError:
                        pass
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import time
                from collections import OrderedDict


                class LRUCache:
                    def __init__(self, capacity: int):
                        if capacity <= 0:
                            raise ValueError("capacity must be positive")
                        self.capacity = int(capacity)
                        self._store: OrderedDict = OrderedDict()

                    def _expired(self, expire_at) -> bool:
                        return expire_at is not None and time.monotonic() >= expire_at

                    def get(self, key, default=None):
                        item = self._store.get(key)
                        if item is None:
                            return default
                        value, expire_at = item
                        if self._expired(expire_at):
                            del self._store[key]
                            return default
                        self._store.move_to_end(key)
                        return value

                    def put(self, key, value, ttl=None) -> None:
                        expire_at = None if ttl is None else time.monotonic() + float(ttl)
                        self._store[key] = (value, expire_at)
                        self._store.move_to_end(key)
                        while len(self._store) > self.capacity:
                            self._store.popitem(last=False)

                    def delete(self, key) -> bool:
                        if key in self._store:
                            del self._store[key]
                            return True
                        return False

                    def __len__(self) -> int:
                        expired_keys = [k for k, (_, exp) in self._store.items() if self._expired(exp)]
                        for k in expired_keys:
                            del self._store[k]
                        return len(self._store)
                '''
            ).strip(),
            "README.md": "# LRU 缓存\n\n## 快速开始\n实例化 LRUCache 后即可运行 get/put/delete。\n\n## 功能说明\n基于 OrderedDict 的 O(1) LRU 缓存。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 120},
            {
                "type": "regex",
                "name": "O(1) 数据结构（OrderedDict 或双向链表指针）",
                "pattern": r"OrderedDict|\bprev\b.*\bnext\b",
                "must": True,
            },
        ],
    },
    # ------------------------------------------------------------------ S03
    {
        "id": "S03",
        "title": "短链生成与解析核心",
        "level": "easy",
        "kind": "module",
        "requirement": "实现短链 ID 生成（Base62 编解码或哈希映射）、碰撞处理与过期时间判断的纯逻辑模块",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 ShortLinkCodec(expire_seconds: float = 3600)。"
            "方法签名：encode(self, url: str, now: float | None = None) -> str，"
            "decode(self, code: str, now: float | None = None) -> str（now 为 None 时用 time.time()）。"
            "规则：encode 对非空 url 生成 Base62 字符集 [0-9A-Za-z] 组成的非空短码；不同 url 生成的短码绝不重复（碰撞时自动再分配新码，"
            "或同一未过期 url 幂等返回同一短码均可，但测试仅要求不同 url 短码互不相同）。"
            "内部存储 (url, created_at)：当 now - created_at > expire_seconds 时该短链过期。"
            "decode 对存在且未过期的短码返回原始 url；对不存在、格式非法或已过期的短码必须抛 ValueError（不允许返回 None 或空串）。"
            "支持快速连续生成 10000 个不同 url 无重复且总耗时 < 5 秒。"
        ),
        "test_code": dedent(
            '''
            import re
            import time
            from solution import ShortLinkCodec


            def test_encode_decode_roundtrip():
                codec = ShortLinkCodec(expire_seconds=3600)
                urls = ["https://example.com/a", "https://example.com/b?x=1&y=2", "https://中文.example/路径?q=中文"]
                for u in urls:
                    code = codec.encode(u, now=1000.0)
                    assert isinstance(code, str) and len(code) >= 2
                    assert re.fullmatch(r"[0-9A-Za-z]+", code)
                    assert codec.decode(code, now=1001.0) == u


            def test_ten_thousand_unique_codes():
                codec = ShortLinkCodec(expire_seconds=3600)
                t0 = time.perf_counter()
                codes = {codec.encode(f"https://example.com/page/{i}", now=1000.0) for i in range(10000)}
                assert len(codes) == 10000
                assert time.perf_counter() - t0 < 5.0


            def test_expiry_and_unknown_code():
                codec = ShortLinkCodec(expire_seconds=10)
                code = codec.encode("https://example.com/exp", now=100.0)
                assert codec.decode(code, now=109.9) == "https://example.com/exp"
                try:
                    codec.decode(code, now=111.0)
                    raise AssertionError("expected ValueError for expired code")
                except ValueError:
                    pass
                for bad in ("not_exist_zzz", "", "@@bad@@"):
                    try:
                        codec.decode(bad, now=105.0)
                        raise AssertionError(f"expected ValueError for {bad}")
                    except ValueError:
                        pass
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import time

                ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


                def _to_base62(num: int) -> str:
                    if num == 0:
                        return "0"
                    chars = []
                    while num > 0:
                        num, rem = divmod(num, 62)
                        chars.append(ALPHABET[rem])
                    return "".join(reversed(chars))


                class ShortLinkCodec:
                    def __init__(self, expire_seconds: float = 3600):
                        self.expire_seconds = float(expire_seconds)
                        self._counter = 1_000_000_007
                        self._code_to_entry: dict[str, tuple[str, float]] = {}
                        self._url_to_code: dict[str, str] = {}

                    def encode(self, url: str, now: float | None = None) -> str:
                        if not isinstance(url, str) or not url:
                            raise ValueError("url must be a non-empty string")
                        ts = time.time() if now is None else float(now)
                        existing = self._url_to_code.get(url)
                        if existing is not None and existing in self._code_to_entry:
                            _, created = self._code_to_entry[existing]
                            if ts - created <= self.expire_seconds:
                                return existing
                        while True:
                            self._counter += 1
                            code = _to_base62(self._counter)
                            if code not in self._code_to_entry:
                                break
                        self._code_to_entry[code] = (url, ts)
                        self._url_to_code[url] = code
                        return code

                    def decode(self, code: str, now: float | None = None) -> str:
                        if not isinstance(code, str) or not code or code not in self._code_to_entry:
                            raise ValueError("short code not found")
                        ts = time.time() if now is None else float(now)
                        url, created = self._code_to_entry[code]
                        if ts - created > self.expire_seconds:
                            raise ValueError("short link expired")
                        return url
                '''
            ).strip(),
            "README.md": "# 短链核心\n\n## 快速开始\nShortLinkCodec 提供 encode/decode 功能。\n\n## 接口说明\nBase62 编解码与过期判断。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 120},
            {
                "type": "regex",
                "name": "Base62 字符表定义",
                "pattern": r"0-9A-Za-z|0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz|base62",
                "must": True,
            },
        ],
    },
    # ------------------------------------------------------------------ S04
    {
        "id": "S04",
        "title": "数据加密封装工具",
        "level": "easy",
        "kind": "module",
        "requirement": "基于标准库或 pyca/cryptography 实现对称加解密封装（AES-GCM 或 Fernet）与密钥管理接口",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 AuthenticatedCipher(key)，构造函数参数 key 支持 str 口令或 bytes 密钥（内部用 hashlib.sha256 等派生 32 字节密钥，"
            "禁止把密钥硬编码在源码中）。实现带完整性认证的随机化对称加密（推荐用 cryptography.fernet.Fernet 或 AES-GCM；"
            "也可仅用标准库 hashlib/hmac + os.urandom 实现计数器密钥流 XOR 加密 + HMAC-SHA256 认证标签的 Encrypt-then-MAC 方案；严禁使用 ECB 模式）。"
            "方法签名：encrypt(self, plaintext: str) -> str（返回可打印 ASCII/URL-safe 字符串 token），"
            "decrypt(self, token: str) -> str。"
            "要求：相同明文两次加密得到不同 token；decrypt(encrypt(p)) == p（含中文、emoji、空串、10k 长文本）；"
            "密文任意字符被篡改、截断、认证标签被改或用错误密钥解密时一律抛 ValueError（不能返回乱码或静默成功）。禁止 import base64 之外的第三方不可用时崩溃。"
        ),
        "test_code": dedent(
            '''
            import base64
            from solution import AuthenticatedCipher


            def test_roundtrip_unicode_and_long():
                c = AuthenticatedCipher("demo-passphrase-123")
                samples = ["", "hello world", "中文测试与 emoji 🚀🔒", "x" * 10000]
                for s in samples:
                    tok = c.encrypt(s)
                    assert isinstance(tok, str) and tok.isprintable()
                    assert c.decrypt(tok) == s


            def test_randomized_ciphertext():
                c = AuthenticatedCipher(b"0" * 32)
                toks = {c.encrypt("same-plaintext") for _ in range(20)}
                assert len(toks) == 20


            def test_tamper_and_truncation_rejected():
                c = AuthenticatedCipher("key-A")
                tok = c.encrypt("sensitive data")
                raw = bytearray(base64.urlsafe_b64decode(tok.encode("ascii") + b"=" * (-len(tok) % 4)))
                raw[-1] ^= 0x01
                bad = base64.urlsafe_b64encode(bytes(raw)).decode("ascii").rstrip("=")
                for bad_tok in (bad, tok[:-4] + "AAAA", tok[: max(4, len(tok) // 3)], "not-valid!!!"):
                    try:
                        c.decrypt(bad_tok)
                        raise AssertionError("tampered token must raise ValueError")
                    except ValueError:
                        pass


            def test_wrong_key_rejected():
                c1 = AuthenticatedCipher("key-1")
                c2 = AuthenticatedCipher("key-2")
                tok = c1.encrypt("msg")
                try:
                    c2.decrypt(tok)
                    raise AssertionError("wrong key must raise ValueError")
                except ValueError:
                    pass
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import base64
                import hashlib
                import hmac
                import os


                class AuthenticatedCipher:
                    """Stdlib-only stream XOR + HMAC-SHA256 (Encrypt-then-MAC) with random nonce."""

                    def __init__(self, key):
                        raw = key.encode("utf-8") if isinstance(key, str) else bytes(key)
                        self._key = hashlib.sha256(raw).digest()

                    def _keystream(self, nonce: bytes, length: int) -> bytes:
                        out = bytearray()
                        counter = 0
                        while len(out) < length:
                            block = hmac.new(self._key, b"enc" + nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
                            out.extend(block)
                            counter += 1
                        return bytes(out[:length])

                    def encrypt(self, plaintext: str) -> str:
                        data = plaintext.encode("utf-8")
                        nonce = os.urandom(16)
                        stream = self._keystream(nonce, len(data))
                        ct = bytes(a ^ b for a, b in zip(data, stream))
                        tag = hmac.new(self._key, b"tag" + nonce + ct, hashlib.sha256).digest()[:16]
                        return base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii").rstrip("=")

                    def decrypt(self, token: str) -> str:
                        try:
                            raw = base64.urlsafe_b64decode(token.encode("ascii") + b"=" * (-len(token) % 4))
                        except Exception as exc:
                            raise ValueError("invalid token encoding") from exc
                        if len(raw) < 32:
                            raise ValueError("token too short")
                        nonce, body, tag = raw[:16], raw[16:-16], raw[-16:]
                        expected = hmac.new(self._key, b"tag" + nonce + body, hashlib.sha256).digest()[:16]
                        if not hmac.compare_digest(tag, expected):
                            raise ValueError("authentication tag mismatch")
                        stream = self._keystream(nonce, len(body))
                        plain = bytes(a ^ b for a, b in zip(body, stream))
                        try:
                            return plain.decode("utf-8")
                        except UnicodeDecodeError as exc:
                            raise ValueError("corrupted plaintext") from exc
                '''
            ).strip(),
            "README.md": "# 认证加密工具\n\n## 快速开始\nAuthenticatedCipher(key) 提供 encrypt/decrypt。\n\n## 安全说明\n随机 nonce 与 HMAC-SHA256 完整性校验。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 150},
            {"type": "regex", "name": "禁止使用 ECB 模式", "pattern": r"\bECB\b|MODE_ECB", "must": False},
            {
                "type": "regex",
                "name": "使用随机数源生成随机化密文",
                "pattern": r"os\.urandom|secrets\.|Fernet|AESGCM",
                "must": True,
            },
        ],
    },
    # ------------------------------------------------------------------ S05
    {
        "id": "S05",
        "title": "日志统计解析器",
        "level": "easy",
        "kind": "module",
        "requirement": "编写解析 Nginx 风格访问日志的脚本，统计状态码分布、Top-N 接口路径与平均响应耗时",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义函数 parse_access_logs(lines: list[str]) -> dict。"
            "输入行格式（空格分隔，时间方括号内可含空格）："
            'ip - user [10/Oct/2024:13:55:36 +0000] "METHOD /path?query HTTP/1.1" status bytes "ref" "ua" latency_ms\n'
            "即行尾依次为：整数状态码 status、字节数 bytes（整数或 '-'）、可选两段引号字段、以及最后一个字段为浮点/整数响应耗时 latency_ms（单位毫秒）。"
            "解析要求：正则提取双引号请求串 `\"...\"`，取请求方法后的第一个 token 作为路径，并去掉 `?` 及之后的查询字符串；"
            "状态码取请求引号闭合后的第一个整数 token；latency_ms 取整行最后一个非空 token 解析为 float。"
            "空行、纯空白行、格式不合法或缺字段/状态码非数字/耗时非数字的脏行一律跳过，不计入任何统计。"
            "返回 dict 固定三个键：\n"
            "1) `status_counts`：dict[int, int]，键为 int 型状态码，值为出现次数；\n"
            "2) `top_paths`：list[tuple[str, int]]，出现次数最多的前 10 个路径 [(path, count), ...]，按次数降序、次数相同时按路径字符串字典序升序；\n"
            "3) `avg_latency_ms`：float，所有有效行 latency_ms 的算术平均值四舍五入保留 2 位小数；若没有任何有效行则返回 0.0，status_counts 为 {}，top_paths 为 []。"
        ),
        "test_code": dedent(
            '''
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
                for inp in ([], ["", "  \\n", "broken"]):
                    res = parse_access_logs(inp)
                    assert res == {"status_counts": {}, "top_paths": [], "avg_latency_ms": 0.0}
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import re
                from collections import Counter

                REQ_RE = re.compile(r'"([^"]*)"')
                STATUS_RE = re.compile(r'^\\s*(\\d{3})\\b')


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
                '''
            ).strip(),
            "README.md": "# 日志统计解析器\n\n## 快速开始\n调用 parse_access_logs(lines) 解析日志。\n\n## 功能\n状态码分布、Top10 路径与平均耗时。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 120},
            {"type": "schema_tokens", "name": "返回结构与状态统计字段", "tokens": ["status_counts", "top_paths", "avg_latency_ms"]},
        ],
    },
    # ------------------------------------------------------------------ S06
    {
        "id": "S06",
        "title": "金额与中文大写转换",
        "level": "easy",
        "kind": "module",
        "requirement": "实现浮点/Decimal 金额（精确到分，处理四舍五入与负数边界）转中文财务大写字符串",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义函数 amount_to_chinese_upper(amount) -> str，支持 int、float、Decimal、str 输入。"
            "精确到分：先用 Decimal(str(amount)) 按 ROUND_HALF_UP 四舍五入到 0.01，再转换。"
            "返回格式严格遵守以下财务规范：\n"
            "- 前缀为 `人民币`，负数在人民币前加 `负`（如 `负人民币壹拾元整`）；绝对值四舍五入后为 0 时返回 `人民币零元整`。\n"
            "- 数字映射：零壹贰叁肆伍陆柒捌玖；单位：拾佰仟（万位用 `万` 分隔，亿位用 `亿` 分隔，万亿级如 9999亿 按 `亿` 组合）。\n"
            "- 整段内连续零只读一个 `零`；万段与亿段之间若高位段未满千位（即万段或个段存在非零且小于 1000）需补一个 `零`（标准四位分组读法）。\n"
            "- 整数部分末尾加 `元`；若角分全为 0，末尾加 `整`；若分非 0 而角为 0，角位写 `零`；小数部分不加 `整`。\n"
            "- 当整数部分为 0 而小数非 0 时省略 `零元` 直接写角分。\n"
            "精确格式示例（必须严格一致）：0 -> `人民币零元整`；10 -> `人民币壹拾元整`；100000 -> `人民币壹拾万元整`；"
            "100010000 -> `人民币壹亿零壹万元整`；100000001 -> `人民币壹亿零壹元整`；1.05 -> `人民币壹元零伍分`；"
            "1.5 -> `人民币壹元伍角`；0.05 -> `人民币伍分`；0.5 -> `人民币伍角`；-12.34 -> `负人民币壹拾贰元叁角肆分`。"
        ),
        "test_code": dedent(
            '''
            from decimal import Decimal
            from solution import amount_to_chinese_upper


            CASES = [
                (0, "人民币零元整"),
                (0.0, "人民币零元整"),
                (10, "人民币壹拾元整"),
                (15, "人民币壹拾伍元整"),
                (100, "人民币壹佰元整"),
                (1000, "人民币壹仟元整"),
                (10000, "人民币壹万元整"),
                (100000, "人民币壹拾万元整"),
                (100010000, "人民币壹亿零壹万元整"),
                (100000001, "人民币壹亿零壹元整"),
                (100100000, "人民币壹亿零壹拾万元整"),
                (1.05, "人民币壹元零伍分"),
                (1.5, "人民币壹元伍角"),
                (0.05, "人民币伍分"),
                (0.5, "人民币伍角"),
                (-12.34, "负人民币壹拾贰元叁角肆分"),
                ("123.456", "人民币壹佰贰拾叁元肆角陆分"),
                (Decimal("0.004"), "人民币零元整"),
                (-0.001, "人民币零元整"),
                (100200300400, "人民币壹仟零贰亿零叁拾万零肆佰元整"),
            ]


            def test_all_exact_cases():
                for val, expected in CASES:
                    got = amount_to_chinese_upper(val)
                    assert got == expected, f"{val!r} -> {got!r} != {expected!r}"


            def test_large_amount_upper_bound():
                got = amount_to_chinese_upper(999999999999.99)
                assert got.startswith("人民币") and got.endswith("玖角玖分")
                assert "万" in got and "亿" in got
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                from decimal import Decimal, ROUND_HALF_UP

                DIGITS = "零壹贰叁肆伍陆柒捌玖"
                SMALL_UNITS = ["", "拾", "佰", "仟"]
                BIG_UNITS = ["", "万", "亿", "万亿"]


                def _four(n: int) -> str:
                    if n == 0:
                        return ""
                    s = ""
                    zero_pending = False
                    for pos in (3, 2, 1, 0):
                        d = (n // (10 ** pos)) % 10
                        if d == 0:
                            if s:
                                zero_pending = True
                        else:
                            if zero_pending:
                                s += "零"
                                zero_pending = False
                            s += DIGITS[d] + SMALL_UNITS[pos]
                    return s


                def _int_to_cn(n: int) -> str:
                    if n == 0:
                        return "零"
                    groups = []
                    while n > 0:
                        groups.append(n % 10000)
                        n //= 10000
                    parts: list[str] = []
                    for idx in range(len(groups) - 1, -1, -1):
                        g = groups[idx]
                        if g == 0:
                            continue
                        if parts and g < 1000:
                            parts.append("零")
                        parts.append(_four(g) + BIG_UNITS[idx])
                    s = "".join(parts)
                    while "零零" in s:
                        s = s.replace("零零", "零")
                    return s


                def amount_to_chinese_upper(amount) -> str:
                    d = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    neg = d < 0
                    d = abs(d)
                    total_fen = int(d * 100)
                    if total_fen == 0:
                        return "人民币零元整"
                    int_part, frac = divmod(total_fen, 100)
                    jiao, fen = divmod(frac, 10)
                    body = ""
                    if int_part > 0:
                        body = _int_to_cn(int_part) + "元"
                    if jiao == 0 and fen == 0:
                        body += "整"
                    else:
                        if jiao > 0:
                            body += DIGITS[jiao] + "角"
                        elif int_part > 0 and fen > 0:
                            body += "零"
                        if fen > 0:
                            body += DIGITS[fen] + "分"
                    return ("负人民币" if neg else "人民币") + body
                '''
            ).strip(),
            "README.md": "# 金额大写转换\n\n## 快速开始\n调用 amount_to_chinese_upper(amount) 转换人民币财务大写。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 150},
            {
                "type": "schema_tokens",
                "name": "包含财务大写数字字符集",
                "tokens": ["壹", "贰", "叁", "陆", "玖"],
            },
        ],
    },
    # ------------------------------------------------------------------ S07
    {
        "id": "S07",
        "title": "JSON 扁平化与还原",
        "level": "easy",
        "kind": "module",
        "requirement": "实现嵌套 dict/list 到点分隔路径键值对的 flatten 与逆操作 unflatten，处理数组下标",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义函数 flatten(obj: dict) -> dict 与 unflatten(flat: dict) -> dict。"
            "路径格式：嵌套 dict 键以英文句点 `.` 连接；list 数组下标使用纯十进制整数段（不带方括号），如 "
            '`{"a": [{"b": 2}]}` -> `{"a.0.b": 2}`，即数组索引段为 `"0"`, `"1"`, ...。\n'
            "空容器保留规则：值为空 dict `{}` 时保留映射为 `{路径: {}}`，值为空 list `[]` 时保留映射为 `{路径: []}`（含嵌套内部的空容器）；顶层空 dict 返回 `{}`。"
            "unflatten 逆运算：键路径中非首段且全为十进制数字的段视为数组下标（自动补齐中间缺失下标为 None 或不越界填充），其余段为 dict 键；"
            "必须满足 unflatten(flatten(obj)) == obj（普通嵌套 dict/list/标量/None/布尔/数字/字符串及嵌套空容器、中文键）。"
        ),
        "test_code": dedent(
            '''
            from solution import flatten, unflatten


            def test_exact_flatten_simple():
                obj = {"a": {"b": 1, "c": [10, {"d": True}]}}
                assert flatten(obj) == {"a.b": 1, "a.c.0": 10, "a.c.1.d": True}


            def test_roundtrip_complex_and_unicode():
                samples = [
                    {},
                    {"a": 1, "b": None, "c": [True, False, None, 0, "x"]},
                    {"用户": {"列表": [{"名称": "甲", "标签": []}, {"名称": "乙", "属性": {}}], "空字典": {}}},
                    {"a": [{"b": [{"c": [1, 2, 3]}]}], "d": []},
                ]
                for s in samples:
                    assert unflatten(flatten(s)) == s


            def test_empty_containers_preserved_exact_keys():
                flat = flatten({"x": {}, "y": [], "z": {"e": {}, "f": []}})
                assert flat == {"x": {}, "y": [], "z.e": {}, "z.f": []}
                assert unflatten({"a.1.b": 5, "a.0.c": 6}) == {"a": [{"c": 6}, {"b": 5}]}
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                def flatten(obj: dict) -> dict:
                    out: dict = {}

                    def walk(val, prefix: str) -> None:
                        if isinstance(val, dict):
                            if not val:
                                if prefix:
                                    out[prefix] = {}
                            else:
                                for k, v in val.items():
                                    key = f"{prefix}.{k}" if prefix else str(k)
                                    walk(v, key)
                        elif isinstance(val, list):
                            if not val:
                                if prefix:
                                    out[prefix] = []
                            else:
                                for i, v in enumerate(val):
                                    key = f"{prefix}.{i}" if prefix else str(i)
                                    walk(v, key)
                        else:
                            if prefix:
                                out[prefix] = val

                    walk(obj, "")
                    return out


            def unflatten(flat: dict) -> dict:
                root: dict = {}

                def set_path(node, segs: list[str], val):
                    seg = segs[0]
                    last = len(segs) == 1
                    if isinstance(node, list):
                        idx = int(seg)
                        while len(node) <= idx:
                            node.append(None)
                        if last:
                            node[idx] = val
                            return
                        want_list = segs[1].isdigit()
                        if not isinstance(node[idx], (list, dict)):
                            node[idx] = [] if want_list else {}
                        set_path(node[idx], segs[1:], val)
                    else:
                        if last:
                            node[seg] = val
                            return
                        want_list = segs[1].isdigit()
                        child = node.get(seg)
                        if not isinstance(child, (list, dict)) or (want_list and not isinstance(child, list)) or (not want_list and not isinstance(child, dict)):
                            node[seg] = [] if want_list else {}
                        set_path(node[seg], segs[1:], val)

                for path, value in flat.items():
                    segs = str(path).split(".")
                    set_path(root, segs, value)
                return root
                '''
            ).strip(),
            "README.md": "# JSON 扁平化\n\n## 快速开始\nflatten 与 unflatten 互逆。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 120},
            {"type": "schema_tokens", "tokens": ["flatten", "unflatten"]},
        ],
    },
    # ------------------------------------------------------------------ S08
    {
        "id": "S08",
        "title": "布隆过滤器模拟",
        "level": "easy",
        "kind": "module",
        "requirement": "实现基于 bitarray 与多哈希种子的简单布隆过滤器，支持 add 和 might_contain 并统计误判率",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 BloomFilter(capacity: int, error_rate: float = 0.01)。"
            "方法签名：add(self, item) -> None、might_contain(self, item) -> bool、"
            "estimated_false_positive_rate(self) -> float。item 支持 str/int 等可转字符串对象（内部统一编码为 utf-8 bytes）。"
            "位数组大小 m 与哈希个数 k 根据 capacity n 与 error_rate 按公式计算（k=round(-ln(p)/ln2)，至少为 1），"
            "使用 hashlib（如 sha256/md5 摘要切分）双哈希 h_i=(h1+i*h2)%m 生成 k 个独立位下标，位数组用 bytearray 或 list[bool]。"
            "已 add 的元素 must might_contain 返回 True（零漏报）；estimated_false_positive_rate 返回当前理论误判率估计 "
            "(1 - exp(-k*n_est/m))^k（n_est 为已插入估计元素数，可用插入次数估计），空过滤器返回 0.0，范围在 [0, 1] 内。"
        ),
        "test_code": dedent(
            '''
            from solution import BloomFilter


            def test_zero_false_negatives_and_fpr_bound():
                bf = BloomFilter(capacity=2000, error_rate=0.01)
                assert bf.estimated_false_positive_rate() == 0.0
                added = [f"member-{i}" for i in range(1000)]
                for x in added:
                    bf.add(x)
                for x in added:
                    assert bf.might_contain(x) is True
                fp = sum(1 for i in range(10000) if bf.might_contain(f"non-member-{i}"))
                assert fp / 10000 < 0.04
                est = bf.estimated_false_positive_rate()
                assert 0.0 < est < 0.05


            def test_int_items_and_independent_instances():
                b1 = BloomFilter(500, 0.05)
                b2 = BloomFilter(500, 0.05)
                for i in range(100):
                    b1.add(i)
                assert all(b1.might_contain(i) for i in range(100))
                assert sum(1 for i in range(100, 200) if b2.might_contain(i)) == 0
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import hashlib
                import math


                class BloomFilter:
                    def __init__(self, capacity: int, error_rate: float = 0.01):
                        n = max(1, int(capacity))
                        p = min(max(float(error_rate), 1e-6), 0.99)
                        self.m = max(64, int(math.ceil(-n * math.log(p) / (math.log(2) ** 2))))
                        self.k = max(1, int(round(-math.log(p) / math.log(2))))
                        self.bits = bytearray(self.m)
                        self.count = 0

                    def _positions(self, item):
                        data = (item if isinstance(item, str) else repr(item)).encode("utf-8")
                        d1 = hashlib.sha256(data).digest()
                        d2 = hashlib.md5(data).digest()
                        h1 = int.from_bytes(d1[:8], "big")
                        h2 = int.from_bytes(d2[:8], "big") or 0x9E3779B97F4A7C15
                        for i in range(self.k):
                            yield (h1 + i * h2) % self.m

                    def add(self, item) -> None:
                        for pos in self._positions(item):
                            self.bits[pos] = 1
                        self.count += 1

                    def might_contain(self, item) -> bool:
                        return all(self.bits[pos] for pos in self._positions(item))

                    def estimated_false_positive_rate(self) -> float:
                        if self.count == 0:
                            return 0.0
                        est = (1.0 - math.exp(-self.k * self.count / self.m)) ** self.k
                        return max(0.0, min(1.0, est))
                '''
            ).strip(),
            "README.md": "# 布隆过滤器\n\n## 快速开始\nBloomFilter(capacity, error_rate) 支持 add/might_contain。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 150},
            {"type": "schema_tokens", "tokens": ["add", "might_contain", "estimated_false_positive_rate"]},
        ],
    },
    # ------------------------------------------------------------------ S09
    {
        "id": "S09",
        "title": "任务优先级调度队列",
        "level": "easy",
        "kind": "module",
        "requirement": "实现支持优先级抢占、同优先级 FIFO 和延迟到期执行的任务队列类",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 PriorityTaskQueue()（可无参构造）。"
            "方法签名：\n"
            "- push(self, task_id: str, priority: float, payload=None, delay_seconds: float = 0.0, now: float | None = None) -> None："
            "now 为基准时间（None 用 time.time()），任务在时刻 ready_ts = now + delay_seconds 到期；\n"
            "- pop(self, now: float | None = None)：返回已到期任务中最高优先级的一个 (task_id, payload) 元组并从队列移除，无到期任务返回 None；\n"
            "- peek_ready(self, now: float | None = None)：返回将被 pop 的同一元组但不移除，无到期任务返回 None；\n"
            "- __len__(self) -> int：返回队列中所有剩余任务数（含尚未到期的延迟任务）。\n"
            "排序规则：priority 数值越大优先级越高；相同 priority 严格按 push 先后顺序（FIFO）出队；"
            "尚未到期（ready_ts > now）的高优先级任务不得阻塞已到期低优先级任务；ready_ts == now 时视为已到期可出队。"
        ),
        "test_code": dedent(
            '''
            from solution import PriorityTaskQueue


            def test_priority_and_fifo():
                q = PriorityTaskQueue()
                q.push("low1", 1, "L1", now=100)
                q.push("high1", 5, "H1", now=101)
                q.push("low2", 1, "L2", now=102)
                q.push("mid1", 3, "M1", now=103)
                q.push("high2", 5, "H2", now=104)
                assert q.pop(now=105) == ("high1", "H1")
                assert q.pop(now=105) == ("high2", "H2")
                assert q.pop(now=105) == ("mid1", "M1")
                assert q.peek_ready(now=105) == ("low1", "L1")
                assert q.pop(now=105) == ("low1", "L1")
                assert q.pop(now=105) == ("low2", "L2")
                assert q.pop(now=105) is None


            def test_delayed_tasks_do_not_block_ready():
                q = PriorityTaskQueue()
                q.push("future-high", 99, payload="later", delay_seconds=50.0, now=100.0)
                q.push("ready-low", 1, payload="now", delay_seconds=0.0, now=100.0)
                assert len(q) == 2
                assert q.peek_ready(now=120.0) == ("ready-low", "now")
                assert q.pop(now=120.0) == ("ready-low", "now")
                assert q.pop(now=149.9) is None
                assert len(q) == 1
                assert q.pop(now=150.0) == ("future-high", "later")
                assert len(q) == 0
                assert q.pop(now=200.0) is None
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import heapq
                import itertools
                import time


                class PriorityTaskQueue:
                    def __init__(self):
                        self._heap: list = []
                        self._seq = itertools.count()

                    def push(self, task_id: str, priority: float, payload=None, delay_seconds: float = 0.0, now: float | None = None) -> None:
                        base = time.time() if now is None else float(now)
                        ready_ts = base + float(delay_seconds)
                        seq = next(self._seq)
                        heapq.heappush(self._heap, (ready_ts, -float(priority), seq, task_id, payload))

                    def _due(self, now: float | None) -> list:
                        ts = time.time() if now is None else float(now)
                        due = [item for item in self._heap if item[0] <= ts]
                        due.sort(key=lambda x: (x[1], x[2]))
                        return due

                    def pop(self, now: float | None = None):
                        due = self._due(now)
                        if not due:
                            return None
                        chosen = due[0]
                        self._heap.remove(chosen)
                        heapq.heapify(self._heap)
                        return (chosen[3], chosen[4])

                    def peek_ready(self, now: float | None = None):
                        due = self._due(now)
                        if not due:
                            return None
                        return (due[0][3], due[0][4])

                    def __len__(self) -> int:
                        return len(self._heap)
                '''
            ).strip(),
            "README.md": "# 优先级任务队列\n\n## 快速开始\nPriorityTaskQueue 支持 push/pop/peek_ready。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 120},
            {"type": "schema_tokens", "tokens": ["push", "pop", "peek_ready"]},
        ],
    },
    # ------------------------------------------------------------------ S10
    {
        "id": "S10",
        "title": "CSV 清洗合并工具",
        "level": "easy",
        "kind": "module",
        "requirement": "读取两个含不同列顺序的 CSV 文件，按指定主键做内连接/左连接并去重输出规范化 CSV",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义函数 merge_csv(csv_text_a: str, csv_text_b: str, key: str, how: str = 'inner', columns: list[str] | None = None) -> str。"
            "使用标准库 csv 模块处理引号包裹的逗号、双引号转义（如 `\"Smith, John\"`）。"
            "主键列名 key 必须在两张表表头中存在（去除 BOM 与首尾空白后匹配），否则抛 ValueError；how 仅支持 'inner' 和 'left'，其他抛 ValueError。\n"
            "- 去重：同一输入 CSV 内重复主键只保留首次出现的行；\n"
            "- 行顺序：inner 取 A 中主键在 B 也出现的键，顺序按 A 首次出现顺序；left 取 A 全部主键，顺序按 A 首次出现顺序；B 中无匹配的行对 left 不丢弃 A，右表字段填空串 `""`；\n"
            "- 输出列顺序：若 columns 非 None，严格按 columns 列表顺序输出（某列不存在则填 `""`）；若 columns 为 None，列顺序为 A 表头原顺序 + B 中独有列按 B 表头顺序追加（key 保持其原位置）；\n"
            "- 格式：返回标准 CSV 文本字符串，包含表头行，行尾统一 `\\n`（使用 csv.writer(..., lineterminator='\\n')），所有值转为字符串，空值写空串。"
        ),
        "test_code": dedent(
            '''
            import csv
            import io
            from solution import merge_csv


            def parse_out(text):
                return list(csv.reader(io.StringIO(text)))


            def test_inner_different_column_order_and_quotes():
                a = 'id,name,dept\\n1,"Smith, John",Eng\\n2,Alice,Ops\\n2,DupRow,Ops\\n3,Bob,HR\\n'
                b = 'dept_extra,id,city\\nX,2,"Shanghai, CN"\\nY,4,Beijing\\n'
                out = merge_csv(a, b, key="id", how="inner")
                rows = parse_out(out)
                assert rows[0] == ["id", "name", "dept", "dept_extra", "city"]
                assert rows[1] == ["2", "Alice", "Ops", "X", "Shanghai, CN"]
                assert len(rows) == 2


            def test_left_missing_right_and_custom_columns():
                a = "id,name\\n1,Alice\\n2,Bob\\n"
                b = "score,id\\n90,1\\n"
                out = merge_csv(a, b, key="id", how="left", columns=["id", "name", "score", "missing_col"])
                assert parse_out(out) == [
                    ["id", "name", "score", "missing_col"],
                    ["1", "Alice", "90", ""],
                    ["2", "Bob", "", ""],
                ]


            def test_invalid_key_and_how():
                for bad_key, bad_how in [("nope", "inner"), ("id", "outer")]:
                    try:
                        merge_csv("id\\n1\\n", "id\\n1\\n", key=bad_key, how=bad_how)
                        raise AssertionError("expected ValueError")
                    except ValueError:
                        pass
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import csv
                import io


                def _read(text: str) -> tuple[list[str], list[dict[str, str]]]:
                    reader = csv.reader(io.StringIO((text or "").lstrip("\\ufeff")))
                    raw_rows = [r for r in reader if r and any(c.strip() for c in r)]
                    if not raw_rows:
                        return [], []
                    header = [h.strip() for h in raw_rows[0]]
                    out = []
                    for row in raw_rows[1:]:
                        out.append({header[i]: (row[i] if i < len(row) else "") for i in range(len(header))})
                    return header, out


                def merge_csv(csv_text_a: str, csv_text_b: str, key: str, how: str = "inner", columns: list[str] | None = None) -> str:
                    if how not in ("inner", "left"):
                        raise ValueError("how must be inner or left")
                    ha, ra = _read(csv_text_a)
                    hb, rb = _read(csv_text_b)
                    if key not in ha or key not in hb:
                        raise ValueError(f"missing key column: {key}")

                    def dedup(rows):
                        seen = {}
                        for r in rows:
                            k = r[key]
                            if k not in seen:
                                seen[k] = r
                        return seen

                    ma, mb = dedup(ra), dedup(rb)
                    if columns is not None:
                        cols = list(columns)
                    else:
                        cols = list(ha) + [c for c in hb if c not in ha]

                    keys = list(ma.keys())
                    if how == "inner":
                        keys = [k for k in keys if k in mb]

                    buf = io.StringIO()
                    writer = csv.writer(buf, lineterminator="\\n")
                    writer.writerow(cols)
                    for k in keys:
                        a_row = ma[k]
                        b_row = mb.get(k)
                        line = []
                        for c in cols:
                            if c in b_row if b_row is not None else False:
                                val = b_row[c]
                            else:
                                val = a_row.get(c, "")
                            line.append("" if val is None else str(val))
                        writer.writerow(line)
                    return buf.getvalue()
                '''
            ).strip(),
            "README.md": "# CSV 合并工具\n\n## 快速开始\nmerge_csv(a, b, key) 返回合并后的 CSV。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 150},
            {"type": "schema_tokens", "tokens": ["csv", "merge_csv", "inner", "left"]},
        ],
    },
]
