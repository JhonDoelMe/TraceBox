from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "authorization",
    "cookie",
    "set-cookie",
    "api_key",
    "apikey",
    "x-api-key",
    "private_key",
    "access_key",
    "client_secret",
    "credit_card",
    "card_number",
    "cvv",
    "ssn",
)

_BEARER_RE = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_KEY_PREFIX_RE = re.compile(r"\btbx_[A-Za-z0-9\-_]{16,}\b")

MAX_DEPTH = 8
MAX_STRING_LEN = 2048
MAX_COLLECTION_ITEMS = 100


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    for token in _SENSITIVE_KEY_TOKENS:
        if token.replace("-", "_") in normalized:
            return True
    return False


def sanitize_string(value: str, max_len: int = MAX_STRING_LEN) -> str:
    cleaned = _BEARER_RE.sub(rf"\1 {REDACTED}", value)
    cleaned = _KEY_PREFIX_RE.sub(REDACTED, cleaned)
    if len(cleaned) > max_len:
        return cleaned[: max_len - 15] + "...[TRUNCATED]"
    return cleaned


def sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if depth >= MAX_DEPTH:
        return "[MAX_DEPTH]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return sanitize_string(value)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= MAX_COLLECTION_ITEMS:
                result["_truncated"] = f"{len(value) - MAX_COLLECTION_ITEMS} keys omitted"
                break
            key_str = str(k)
            if _is_sensitive_key(key_str):
                result[key_str] = REDACTED
            else:
                result[key_str] = sanitize_value(v, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        items = [sanitize_value(item, depth=depth + 1) for item in value[:MAX_COLLECTION_ITEMS]]
        if len(value) > MAX_COLLECTION_ITEMS:
            items.append(f"...[{len(value) - MAX_COLLECTION_ITEMS} items omitted]")
        return items
    return sanitize_string(str(value))
