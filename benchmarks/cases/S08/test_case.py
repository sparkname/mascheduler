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
