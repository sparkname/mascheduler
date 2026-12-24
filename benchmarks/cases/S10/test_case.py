import csv
import io
from solution import merge_csv


def parse_out(text):
    return list(csv.reader(io.StringIO(text)))


def test_inner_different_column_order_and_quotes():
    a = 'id,name,dept\n1,"Smith, John",Eng\n2,Alice,Ops\n2,DupRow,Ops\n3,Bob,HR\n'
    b = 'dept_extra,id,city\nX,2,"Shanghai, CN"\nY,4,Beijing\n'
    out = merge_csv(a, b, key="id", how="inner")
    rows = parse_out(out)
    assert rows[0] == ["id", "name", "dept", "dept_extra", "city"]
    assert rows[1] == ["2", "Alice", "Ops", "X", "Shanghai, CN"]
    assert len(rows) == 2


def test_left_missing_right_and_custom_columns():
    a = "id,name\n1,Alice\n2,Bob\n"
    b = "score,id\n90,1\n"
    out = merge_csv(a, b, key="id", how="left", columns=["id", "name", "score", "missing_col"])
    assert parse_out(out) == [
        ["id", "name", "score", "missing_col"],
        ["1", "Alice", "90", ""],
        ["2", "Bob", "", ""],
    ]


def test_invalid_key_and_how():
    for bad_key, bad_how in [("nope", "inner"), ("id", "outer")]:
        try:
            merge_csv("id\n1\n", "id\n1\n", key=bad_key, how=bad_how)
            raise AssertionError("expected ValueError")
        except ValueError:
            pass
