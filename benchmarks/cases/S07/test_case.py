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
