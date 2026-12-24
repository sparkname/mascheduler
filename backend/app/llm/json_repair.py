"""Tolerant JSON extraction and lightweight repair for LLM outputs (§3.1)."""
from __future__ import annotations

import json
import re
from typing import Any

from app.core.exceptions import JSONRepairError

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)\s*```", re.DOTALL)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _strip_fences(text: str) -> str:
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    return text.strip()


def _extract_balanced(text: str) -> str | None:
    """Extract the first balanced {...} or [...] block, respecting strings and escapes."""
    start = None
    opener = None
    pairs = {"{": "}", "[": "]"}
    for i, ch in enumerate(text):
        if ch in ("{", "["):
            start = i
            opener = ch
            break
    if start is None or opener is None:
        return None

    closer = pairs[opener]
    stack = [closer]
    in_str = False
    escape = False
    quote_char = ""

    for j in range(start + 1, len(text)):
        ch = text[j]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote_char:
                in_str = False
            continue
        if ch in ('"', "'"):
            in_str = True
            quote_char = ch
            continue
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in ("}", "]"):
            if stack and ch == stack[-1]:
                stack.pop()
                if not stack:
                    return text[start : j + 1]
            else:
                return None
    return None


def loads(raw: str) -> Any:
    """Parse JSON with fence stripping, balanced extraction and trailing-comma repair.

    Raises JSONRepairError when still unparseable.
    """
    if raw is None or not str(raw).strip():
        raise JSONRepairError("模型输出为空，无法解析 JSON")

    candidates: list[str] = [str(raw).strip(), _strip_fences(str(raw))]
    balanced = _extract_balanced(_strip_fences(str(raw)))
    if balanced:
        candidates.append(balanced)

    last_err: Exception | None = None
    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError as exc:
            last_err = exc
        # single-quote to double-quote fallback (only when standard attempts fail)
        fixed = _TRAILING_COMMA_RE.sub(r"\1", cand)
        try:
            return json.loads(fixed)
        except json.JSONDecodeError as exc:
            last_err = exc

    raise JSONRepairError(f"JSON 解析失败: {last_err}")
