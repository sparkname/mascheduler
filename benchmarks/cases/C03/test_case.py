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
