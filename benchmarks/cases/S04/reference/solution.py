import base64
import hashlib
import hmac
import os


class AuthenticatedCipher:
    """Stdlib-only stream XOR + HMAC-SHA256 (Encrypt-then-MAC) with random nonce."""

    def __init__(self, key):
        raw = key.encode("utf-8") if isinstance(key, str) else bytes(key)
        self._key = hashlib.sha256(raw).digest()

    def _keystream(self, nonce: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            block = hmac.new(self._key, b"enc" + nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
            out.extend(block)
            counter += 1
        return bytes(out[:length])

    def encrypt(self, plaintext: str) -> str:
        data = plaintext.encode("utf-8")
        nonce = os.urandom(16)
        stream = self._keystream(nonce, len(data))
        ct = bytes(a ^ b for a, b in zip(data, stream))
        tag = hmac.new(self._key, b"tag" + nonce + ct, hashlib.sha256).digest()[:16]
        return base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii").rstrip("=")

    def decrypt(self, token: str) -> str:
        try:
            raw = base64.urlsafe_b64decode(token.encode("ascii") + b"=" * (-len(token) % 4))
        except Exception as exc:
            raise ValueError("invalid token encoding") from exc
        if len(raw) < 32:
            raise ValueError("token too short")
        nonce, body, tag = raw[:16], raw[16:-16], raw[-16:]
        expected = hmac.new(self._key, b"tag" + nonce + body, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, expected):
            raise ValueError("authentication tag mismatch")
        stream = self._keystream(nonce, len(body))
        plain = bytes(a ^ b for a, b in zip(body, stream))
        try:
            return plain.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("corrupted plaintext") from exc
