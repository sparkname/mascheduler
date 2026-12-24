import time

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def _to_base62(num: int) -> str:
    if num == 0:
        return "0"
    chars = []
    while num > 0:
        num, rem = divmod(num, 62)
        chars.append(ALPHABET[rem])
    return "".join(reversed(chars))


class ShortLinkCodec:
    def __init__(self, expire_seconds: float = 3600):
        self.expire_seconds = float(expire_seconds)
        self._counter = 1_000_000_007
        self._code_to_entry: dict[str, tuple[str, float]] = {}
        self._url_to_code: dict[str, str] = {}

    def encode(self, url: str, now: float | None = None) -> str:
        if not isinstance(url, str) or not url:
            raise ValueError("url must be a non-empty string")
        ts = time.time() if now is None else float(now)
        existing = self._url_to_code.get(url)
        if existing is not None and existing in self._code_to_entry:
            _, created = self._code_to_entry[existing]
            if ts - created <= self.expire_seconds:
                return existing
        while True:
            self._counter += 1
            code = _to_base62(self._counter)
            if code not in self._code_to_entry:
                break
        self._code_to_entry[code] = (url, ts)
        self._url_to_code[url] = code
        return code

    def decode(self, code: str, now: float | None = None) -> str:
        if not isinstance(code, str) or not code or code not in self._code_to_entry:
            raise ValueError("short code not found")
        ts = time.time() if now is None else float(now)
        url, created = self._code_to_entry[code]
        if ts - created > self.expire_seconds:
            raise ValueError("short link expired")
        return url
