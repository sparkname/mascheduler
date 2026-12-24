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
