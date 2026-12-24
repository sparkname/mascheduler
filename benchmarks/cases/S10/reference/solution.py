import csv
import io


def _read(text: str) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.reader(io.StringIO((text or "").lstrip("\ufeff")))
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
    writer = csv.writer(buf, lineterminator="\n")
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
