from solution import MeetingRoomService

BASE = 1767225600  # fixed epoch base


def test_adjacent_boundary_allowed_overlap_rejected():
    s = MeetingRoomService()
    s.add_room("R1")
    b1 = s.book("R1", "u1", BASE, BASE + 3600)
    # 相接不算冲突
    b2 = s.book("R1", "u2", BASE + 3600, BASE + 7200)
    assert isinstance(b1, int) and isinstance(b2, int)
    # 真重叠拒绝
    for st, en in [(BASE + 1800, BASE + 5400), (BASE - 10, BASE + 1), (BASE, BASE + 3600)]:
        try:
            s.book("R1", "u3", st, en)
            raise AssertionError("overlap must raise ValueError")
        except ValueError:
            pass
    # 不同会议室不受影响
    s.add_room("R2")
    s.book("R2", "u3", BASE, BASE + 3600)


def test_free_slots_and_cancel_rebook():
    s = MeetingRoomService()
    s.add_room("M")
    b1 = s.book("M", "a", BASE + 3600, BASE + 7200)
    s.book("M", "b", BASE + 10800, BASE + 14400)
    slots = s.free_slots("M", BASE, BASE + 86400)
    assert slots == [
        (BASE, BASE + 3600),
        (BASE + 7200, BASE + 10800),
        (BASE + 14400, BASE + 86400),
    ]
    assert s.cancel(b1) is True
    assert s.cancel(b1) is False
    s.book("M", "c", BASE + 3600, BASE + 7200)


def test_invalid_time_and_missing_room():
    s = MeetingRoomService()
    s.add_room("A")
    for st, en in [(100, 100), (200, 100)]:
        try:
            s.book("A", "u", st, en)
            raise AssertionError("expected ValueError")
        except ValueError:
            pass
