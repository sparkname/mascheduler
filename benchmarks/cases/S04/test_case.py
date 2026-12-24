import base64
from solution import AuthenticatedCipher


def test_roundtrip_unicode_and_long():
    c = AuthenticatedCipher("demo-passphrase-123")
    samples = ["", "hello world", "中文测试与 emoji 🚀🔒", "x" * 10000]
    for s in samples:
        tok = c.encrypt(s)
        assert isinstance(tok, str) and tok.isprintable()
        assert c.decrypt(tok) == s


def test_randomized_ciphertext():
    c = AuthenticatedCipher(b"0" * 32)
    toks = {c.encrypt("same-plaintext") for _ in range(20)}
    assert len(toks) == 20


def test_tamper_and_truncation_rejected():
    c = AuthenticatedCipher("key-A")
    tok = c.encrypt("sensitive data")
    raw = bytearray(base64.urlsafe_b64decode(tok.encode("ascii") + b"=" * (-len(tok) % 4)))
    raw[-1] ^= 0x01
    bad = base64.urlsafe_b64encode(bytes(raw)).decode("ascii").rstrip("=")
    for bad_tok in (bad, tok[:-4] + "AAAA", tok[: max(4, len(tok) // 3)], "not-valid!!!"):
        try:
            c.decrypt(bad_tok)
            raise AssertionError("tampered token must raise ValueError")
        except ValueError:
            pass


def test_wrong_key_rejected():
    c1 = AuthenticatedCipher("key-1")
    c2 = AuthenticatedCipher("key-2")
    tok = c1.encrypt("msg")
    try:
        c2.decrypt(tok)
        raise AssertionError("wrong key must raise ValueError")
    except ValueError:
        pass
