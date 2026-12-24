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
