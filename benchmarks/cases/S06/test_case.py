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
