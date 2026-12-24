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
