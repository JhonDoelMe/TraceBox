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
    "x-sentry-auth",
    "private_key",
    "access_key",
    "client_secret",
    "refresh_token",
    "id_token",
    "session_id",
    "sessionid",
    "csrf",
    "sentry_dsn",
    "dsn",
    "webhook_secret",
    "signature",
    "credit_card",
    "card_number",
    "cvv",
    "cvc",
    "ssn",
    "pin_code",
    "otp",
)

# High-confidence secret value patterns (applied to EVERY string in payload)
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_KEY_PREFIX_RE = re.compile(r"\btbx_[A-Za-z0-9\-_]{16,}\b")

# URLs with embedded credentials: scheme://user:password@host -> scheme://user:[REDACTED]@host
_URL_CREDS_RE = re.compile(
    r"(\b(?:postgres|postgresql|mysql|mariadb|mongodb|redis|rediss|amqp|amqps|http|https|ftp|sftp)(?:\+[a-z0-9_]+)?://[^:@/\s]{1,64}:)([^@/\s]{1,256})(@)",
    re.IGNORECASE,
)
# Sensitive query-string params inside URLs
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|access_token|refresh_token|id_token|api_key|apikey|key|secret|password|passwd|pwd|sentry_key|sig|signature|auth|code)=)([^&#\s]+)",
    re.IGNORECASE,
)
# Cloud & third-party provider live keys/tokens
_PROVIDER_SECRETS_RE = re.compile(
    r"(?:"
    r"\b\d{8,11}:AA[A-Za-z0-9_-]{28,}\b"  # Telegram Bot Token
    r"|\bGOCSPX-[A-Za-z0-9_-]{12,}\b"  # Google OAuth Client Secret
    r"|\bAIza[0-9A-Za-z_-]{30,}\b"  # Google / Firebase API Key
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}\b"  # GitHub Classic Token
    r"|\bgithub_pat_[A-Za-z0-9_]{30,}\b"  # GitHub Fine-Grained PAT
    r"|\bglpat-[A-Za-z0-9_-]{16,}\b"  # GitLab PAT
    r"|\bAKIA[0-9A-Z]{16}\b"  # AWS Access Key ID
    r"|\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b"  # OpenAI / Stripe Secret Key
    r"|\brk_(?:live|test)_[A-Za-z0-9]{20,}\b"  # Stripe Restricted Key
    r"|\bxox[baprs]-[A-Za-z0-9-]{16,}\b"  # Slack Token
    r"|\benc:v1:[A-Za-z0-9_=+-]{20,}\b"  # Fernet encrypted token payload
    r")"
)
# Inline key=value or "password": "..." pairs inside logs/stacktraces
_INLINE_KV_RE = re.compile(
    r"(\b(?:password|passwd|pwd|secret|api_key|apikey|access_token|refresh_token|client_secret|private_key)\b\s*[:=]\s*['\"]?)([^\s'\",;}{)\]]{4,})",
    re.IGNORECASE,
)
# Potential 13-19 digit payment cards (validated with Luhn to avoid false positives)
_CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")

MAX_DEPTH = 8
MAX_STRING_LEN = 2048
MAX_COLLECTION_ITEMS = 100
MAX_CUSTOM_PATTERNS = 25
MAX_CUSTOM_PATTERN_LEN = 120


def _luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _scrub_cards(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        digits = re.sub(r"[ -]", "", raw)
        if _luhn_valid(digits):
            return REDACTED
        return raw

    return _CARD_CANDIDATE_RE.sub(_replace, text)


def _get_custom_patterns() -> list[str]:
    """Load optional admin-configured literal scrub tokens from runtime instance settings."""
    try:
        from app.services.settings import get_effective_settings

        raw = str(get_effective_settings().get("custom_scrub_patterns") or "")
    except Exception:
        return []
    out: list[str] = []
    for line in raw.splitlines():
        token = line.strip()
        if len(token) >= 3 and len(token) <= MAX_CUSTOM_PATTERN_LEN:
            out.append(token)
        if len(out) >= MAX_CUSTOM_PATTERNS:
            break
    return out


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    for token in _SENSITIVE_KEY_TOKENS:
        if token.replace("-", "_") in normalized:
            return True
    return False


def sanitize_string(
    value: str,
    max_len: int = MAX_STRING_LEN,
    *,
    extra_patterns: list[str] | None = None,
) -> str:
    cleaned = _PEM_PRIVATE_KEY_RE.sub(REDACTED, value)
    cleaned = _BEARER_RE.sub(rf"\1 {REDACTED}", cleaned)
    cleaned = _JWT_RE.sub(REDACTED, cleaned)
    cleaned = _KEY_PREFIX_RE.sub(REDACTED, cleaned)
    cleaned = _URL_CREDS_RE.sub(rf"\1{REDACTED}\3", cleaned)
    cleaned = _QUERY_SECRET_RE.sub(rf"\1{REDACTED}", cleaned)
    cleaned = _PROVIDER_SECRETS_RE.sub(REDACTED, cleaned)
    cleaned = _INLINE_KV_RE.sub(rf"\1{REDACTED}", cleaned)
    cleaned = _scrub_cards(cleaned)

    patterns = extra_patterns if extra_patterns is not None else _get_custom_patterns()
    for pat in patterns:
        cleaned = re.sub(re.escape(pat), REDACTED, cleaned, flags=re.IGNORECASE)

    if len(cleaned) > max_len:
        return cleaned[: max_len - 15] + "...[TRUNCATED]"
    return cleaned


def sanitize_value(
    value: Any,
    *,
    depth: int = 0,
    extra_patterns: list[str] | None = None,
) -> Any:
    if depth >= MAX_DEPTH:
        return "[MAX_DEPTH]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    patterns = extra_patterns if extra_patterns is not None else (_get_custom_patterns() if depth == 0 else [])
    if isinstance(value, str):
        return sanitize_string(value, extra_patterns=patterns)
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
                result[key_str] = sanitize_value(v, depth=depth + 1, extra_patterns=patterns)
        return result
    if isinstance(value, (list, tuple)):
        items = [
            sanitize_value(item, depth=depth + 1, extra_patterns=patterns)
            for item in value[:MAX_COLLECTION_ITEMS]
        ]
        if len(value) > MAX_COLLECTION_ITEMS:
            items.append(f"...[{len(value) - MAX_COLLECTION_ITEMS} items omitted]")
        return items
    return sanitize_string(str(value), extra_patterns=patterns)
