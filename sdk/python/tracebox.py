"""TraceBox Python micro-SDK & Logging Integration (zero external dependencies).

Provides:
- Non-blocking background delivery queue with drop accounting, retries, exponential backoff,
  jitter, and HTTP 429 Retry-After support.
- Client-side Zero-Leak secret scrubbing before payloads leave the host.
- Python logging.Handler (WARNING / ERROR / CRITICAL + logger.exception traceback) with
  strict recursion prevention and middleware<->logging deduplication.
- Early-boot bounded ring buffer so startup warnings/errors emitted before config loads
  are captured and flushed once init() succeeds.
- FastAPI/Starlette ASGI middleware with request_id & contextvars propagation.
- Bounded graceful flush/close during application lifespan shutdown.
"""
from __future__ import annotations

import atexit
import contextlib
import contextvars
import json
import linecache
import logging
import os
import queue
import random
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Iterator

logger = logging.getLogger("tracebox.sdk")

_SDK_USER_AGENT = "tracebox-python/0.9.2"
_REDACTED = "[REDACTED]"
_MAX_PAYLOAD_BYTES = 240_000  # Stay safely under TraceBox default 256 KB limit
_MAX_EARLY_BUFFER = 50
_MAX_RETRY_AFTER_SEC = 15.0

_SENSITIVE_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-sentry-auth",
        "x-telegram-bot-api-secret-token",
        "proxy-authorization",
    }
)

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "authorization",
    "cookie",
    "set_cookie",
    "api_key",
    "apikey",
    "x_api_key",
    "x_sentry_auth",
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

_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_TBX_KEY_RE = re.compile(r"\btbx_[A-Za-z0-9\-_]{16,}\b")
_URL_CREDS_RE = re.compile(
    r"(\b(?:postgres|postgresql|mysql|mariadb|mongodb|redis|rediss|amqp|amqps|http|https|ftp|sftp)(?:\+[a-z0-9_]+)?://[^:@/\s]{1,64}:)([^@/\s]{1,256})(@)",
    re.IGNORECASE,
)
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|access_token|refresh_token|id_token|api_key|apikey|key|secret|password|passwd|pwd|sentry_key|sig|signature|auth|code)=)([^&#\s]+)",
    re.IGNORECASE,
)
_PROVIDER_SECRETS_RE = re.compile(
    r"(?:"
    r"\b\d{8,11}:AA[A-Za-z0-9_-]{28,}\b"
    r"|\bGOCSPX-[A-Za-z0-9_-]{12,}\b"
    r"|\bAIza[0-9A-Za-z_-]{30,}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{30,}\b"
    r"|\bglpat-[A-Za-z0-9_-]{16,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b"
    r"|\brk_(?:live|test)_[A-Za-z0-9]{20,}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{16,}\b"
    r"|\benc:v1:[A-Za-z0-9_=+-]{20,}\b"
    r")"
)
_INLINE_KV_RE = re.compile(
    r"(\b(?:password|passwd|pwd|secret|api_key|apikey|access_token|refresh_token|client_secret|private_key)\b\s*[:=]\s*['\"]?)([^\s'\",;}{)\]]{4,})",
    re.IGNORECASE,
)
_CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_FP_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_FP_IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_FP_HEX_RE = re.compile(r"\b0x[0-9a-f]+\b", re.IGNORECASE)
_FP_NUM_RE = re.compile(r"\b\d+\b")
_FP_WS_RE = re.compile(r"\s+")


def _normalize_log_fingerprint_msg(raw_template: str) -> str:
    txt = scrub_string(str(raw_template or ""), max_len=256)
    txt = _FP_UUID_RE.sub("<uuid>", txt)
    txt = _FP_IP_RE.sub("<ip>", txt)
    txt = _FP_HEX_RE.sub("<hex>", txt)
    txt = _FP_NUM_RE.sub("<num>", txt)
    return _FP_WS_RE.sub(" ", txt).strip().lower()[:180]

# Context variables for request & domain metadata propagation
_request_ctx_var: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "tracebox_request_ctx", default=None
)
_domain_ctx_var: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "tracebox_domain_ctx", default=None
)

# Thread-local recursion guard for logging handler & sender thread
_in_handler = threading.local()
_SENDER_THREAD_NAME = "tracebox-sender"
_IGNORED_LOGGER_PREFIXES = ("tracebox", "tracebox.sdk")

_LOGGING_LEVEL_MAP: dict[int, str] = {
    logging.DEBUG: "debug",
    logging.INFO: "info",
    logging.WARNING: "warning",
    logging.ERROR: "error",
    logging.CRITICAL: "fatal",
}


def _luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    for idx, ch in enumerate(digits[::-1]):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _scrub_cards(text: str) -> str:
    def _rep(m: re.Match[str]) -> str:
        raw = m.group(0)
        digits = re.sub(r"[ -]", "", raw)
        return _REDACTED if _luhn_valid(digits) else raw

    return _CARD_CANDIDATE_RE.sub(_rep, text)


def scrub_string(value: str, max_len: int = 4096) -> str:
    out = _PEM_PRIVATE_KEY_RE.sub(_REDACTED, value)
    out = _BEARER_RE.sub(rf"\1 {_REDACTED}", out)
    out = _JWT_RE.sub(_REDACTED, out)
    out = _TBX_KEY_RE.sub(_REDACTED, out)
    out = _URL_CREDS_RE.sub(rf"\1{_REDACTED}\3", out)
    out = _QUERY_SECRET_RE.sub(rf"\1{_REDACTED}", out)
    out = _PROVIDER_SECRETS_RE.sub(_REDACTED, out)
    out = _INLINE_KV_RE.sub(rf"\1{_REDACTED}", out)
    out = _scrub_cards(out)
    if len(out) > max_len:
        return out[: max_len - 15] + "...[TRUNCATED]"
    return out


def _is_sensitive_key(key: str) -> bool:
    norm = key.strip().lower().replace("-", "_")
    return any(tok in norm for tok in _SENSITIVE_KEY_TOKENS)


def scrub_object(value: Any, depth: int = 0) -> Any:
    if depth >= 7:
        return "[MAX_DEPTH]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return scrub_string(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= 100:
                out["_truncated"] = f"{len(value) - 100} keys omitted"
                break
            ks = str(k)
            out[ks] = _REDACTED if _is_sensitive_key(ks) else scrub_object(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        items = [scrub_object(i, depth + 1) for i in value[:100]]
        if len(value) > 100:
            items.append(f"...[{len(value) - 100} items omitted]")
        return items
    return scrub_string(str(value))


def scrub_query_string(raw_qs: str) -> str:
    if not raw_qs:
        return ""
    try:
        pairs = urllib.parse.parse_qsl(raw_qs, keep_blank_values=True)
    except Exception:
        return scrub_string(raw_qs, max_len=512)
    cleaned: list[tuple[str, str]] = []
    for k, v in pairs:
        if _is_sensitive_key(k) or k.lower() in ("key", "auth", "code", "sig", "sentry_key"):
            cleaned.append((k, _REDACTED))
        else:
            cleaned.append((k, scrub_string(v, max_len=256)))
    return urllib.parse.urlencode(cleaned)


@contextlib.contextmanager
def bind_context(
    *,
    facility_id: int | str | None = None,
    generator_id: int | str | None = None,
    operation: str | None = None,
    extra: dict[str, Any] | None = None,
) -> Iterator[None]:
    """Attach optional domain context to events/logs emitted inside this block."""
    prev = _domain_ctx_var.get()
    merged = dict(prev or {})
    if facility_id is not None:
        merged["facility_id"] = str(facility_id)
    if generator_id is not None:
        merged["generator_id"] = str(generator_id)
    if operation is not None:
        merged["operation"] = str(operation)
    if extra:
        merged.update(extra)
    token = _domain_ctx_var.set(merged)
    try:
        yield
    finally:
        _domain_ctx_var.reset(token)


class _EventDeduplicator:
    """Short-window event deduplicator preserving distinct real incidents."""

    def __init__(self, window_seconds: float = 5.0, max_entries: int = 512) -> None:
        self._window = window_seconds
        self._max_entries = max_entries
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def is_duplicate(self, key: str) -> bool:
        if self._window <= 0:
            return False
        now = time.monotonic()
        with self._lock:
            if len(self._seen) >= self._max_entries:
                cutoff = now - self._window
                expired = [k for k, ts in self._seen.items() if ts <= cutoff]
                for k in expired:
                    self._seen.pop(k, None)
                if len(self._seen) >= self._max_entries:
                    self._seen.clear()
            prev = self._seen.get(key)
            if prev is not None and (now - prev) < self._window:
                return True
            self._seen[key] = now
            return False

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


def _parse_retry_after(headers: Any) -> float | None:
    if not headers:
        return None
    raw = headers.get("Retry-After") if hasattr(headers, "get") else None
    if not raw:
        return None
    try:
        val = float(str(raw).strip())
        if val > 0:
            return min(val, _MAX_RETRY_AFTER_SEC)
    except ValueError:
        pass
    return None


def _serialize_bounded_payload(payload: dict[str, Any]) -> bytes:
    safe_payload = scrub_object(payload)
    data = json.dumps(safe_payload, ensure_ascii=False, default=str).encode("utf-8")
    if len(data) <= _MAX_PAYLOAD_BYTES:
        return data

    # Trim heavy optional fields while preserving core diagnostics & event_id
    trimmed = dict(safe_payload)
    trimmed.pop("breadcrumbs", None)
    if isinstance(trimmed.get("extra"), dict):
        trimmed["extra"] = {"_truncated": "payload trimmed to fit max body size"}
    if isinstance(trimmed.get("stacktrace"), list) and len(trimmed["stacktrace"]) > 30:
        trimmed["stacktrace"] = trimmed["stacktrace"][-30:]
    if isinstance(trimmed.get("message"), str) and len(trimmed["message"]) > 2048:
        trimmed["message"] = trimmed["message"][:2033] + "...[TRUNCATED]"
    return json.dumps(trimmed, ensure_ascii=False, default=str).encode("utf-8")


class _TraceBoxClient:
    def __init__(
        self,
        *,
        url: str,
        api_key: str,
        environment: str = "production",
        release: str | None = None,
        platform: str = "python",
        in_app_prefixes: tuple[str, ...] = (),
        timeout: float = 3.0,
        max_queue_size: int = 200,
        max_retries: int = 3,
        retry_backoff: float = 0.5,
        dedup_window_seconds: float = 5.0,
    ) -> None:
        self.ingest_url = url.rstrip("/") + "/api/v1/ingest"
        self.api_key = api_key
        self.environment = environment
        self.release = release
        self.platform = platform
        self.in_app_prefixes = in_app_prefixes
        self.timeout = max(0.5, float(timeout))
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))

        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=max(1, max_queue_size))
        self._dedup = _EventDeduplicator(window_seconds=dedup_window_seconds)
        self._closing = threading.Event()
        self._stop_event = threading.Event()
        self._stats_lock = threading.Lock()
        self.sent_count = 0
        self.dropped_count = 0
        self.failed_count = 0
        self.retried_count = 0

        self._worker = threading.Thread(
            target=self._run_worker, name=_SENDER_THREAD_NAME, daemon=True
        )
        self._worker.start()

    def stats(self) -> dict[str, int]:
        with self._stats_lock:
            return {
                "queued": self._queue.qsize(),
                "sent": self.sent_count,
                "dropped": self.dropped_count,
                "failed": self.failed_count,
                "retried": self.retried_count,
            }

    def enqueue(self, payload: dict[str, Any], *, dedup_key: str | None = None) -> bool:
        if self._closing.is_set():
            with self._stats_lock:
                self.dropped_count += 1
            return False
        if dedup_key and self._dedup.is_duplicate(dedup_key):
            return False
        try:
            self._queue.put_nowait(payload)
            return True
        except queue.Full:
            with self._stats_lock:
                self.dropped_count += 1
            return False

    def flush(self, timeout: float = 3.0) -> bool:
        done = threading.Event()

        def _wait() -> None:
            self._queue.join()
            done.set()

        t = threading.Thread(target=_wait, name="tracebox-flusher", daemon=True)
        t.start()
        return done.wait(timeout=max(0.1, float(timeout)))

    def close(self, timeout: float = 3.0) -> bool:
        """Stop accepting new events, drain queued events within timeout, and stop sender."""
        self._closing.set()
        self._stop_event.set()
        self._worker.join(timeout=max(0.1, float(timeout)))
        return not self._worker.is_alive()

    def _sleep_interruptible(self, seconds: float) -> None:
        if seconds <= 0:
            return
        # Cap retry wait when shutting down so close(timeout) finishes promptly
        if self._closing.is_set():
            seconds = min(seconds, 0.25)
        time.sleep(seconds)

    def _send(self, payload: dict[str, Any]) -> bool:
        data = _serialize_bounded_payload(payload)
        attempts = 1 + self.max_retries

        for attempt in range(1, attempts + 1):
            req = urllib.request.Request(
                self.ingest_url,
                data=data,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-API-Key": self.api_key,
                    "User-Agent": _SDK_USER_AGENT,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp.read(64)
                with self._stats_lock:
                    self.sent_count += 1
                return True
            except urllib.error.HTTPError as exc:
                code = int(getattr(exc, "code", 0) or 0)
                retry_after = _parse_retry_after(getattr(exc, "headers", None)) if code == 429 else None
                # Non-retryable client/auth/size errors: 400, 401, 403, 413, 422
                retryable = code == 429 or code >= 500
                if not retryable or attempt >= attempts:
                    with self._stats_lock:
                        self.failed_count += 1
                    logger.debug("TraceBox rejected event HTTP %s (attempt %d/%d)", code, attempt, attempts)
                    return False

                with self._stats_lock:
                    self.retried_count += 1
                if retry_after is not None:
                    delay = retry_after
                else:
                    base = self.retry_backoff * (2 ** (attempt - 1))
                    delay = base * (0.5 + random.random() * 0.5) if base > 0 else 0.0
                self._sleep_interruptible(delay)
            except Exception as exc:
                if attempt >= attempts:
                    with self._stats_lock:
                        self.failed_count += 1
                    logger.debug("TraceBox delivery failed after %d attempts: %s", attempt, exc)
                    return False

                with self._stats_lock:
                    self.retried_count += 1
                base = self.retry_backoff * (2 ** (attempt - 1))
                delay = base * (0.5 + random.random() * 0.5) if base > 0 else 0.0
                self._sleep_interruptible(delay)
        return False

    def _run_worker(self) -> None:
        while True:
            try:
                payload = self._queue.get(timeout=0.15)
            except queue.Empty:
                if self._stop_event.is_set():
                    break
                continue
            try:
                self._send(payload)
            finally:
                self._queue.task_done()


_client_lock = threading.Lock()
_client: _TraceBoxClient | None = None
_atexit_registered = False

# Early-boot ring buffer for warnings/errors emitted before init() loads DB config
_early_buffer_enabled = False
_early_buffer: deque[tuple[dict[str, Any], str | None]] = deque(maxlen=_MAX_EARLY_BUFFER)
_early_buffer_lock = threading.Lock()
_logging_handler: TraceBoxLoggingHandler | None = None


def enable_early_buffering() -> None:
    """Buffer pre-init warnings/errors until init() is called during startup."""
    global _early_buffer_enabled
    with _early_buffer_lock:
        _early_buffer_enabled = True


def discard_early_buffer() -> None:
    """Disable early buffering and clear any pending pre-init events."""
    global _early_buffer_enabled
    with _early_buffer_lock:
        _early_buffer_enabled = False
        _early_buffer.clear()


def _shutdown_atexit() -> None:
    close(timeout=2.0)


def init(
    *,
    url: str,
    api_key: str,
    environment: str = "production",
    release: str | None = None,
    platform: str = "python",
    in_app_prefixes: list[str] | tuple[str, ...] | None = None,
    timeout: float = 3.0,
    max_queue_size: int = 200,
    max_retries: int = 3,
    retry_backoff: float = 0.5,
    dedup_window_seconds: float = 5.0,
) -> None:
    """Initialize (or disable) global TraceBox client safely; flushes any early-boot buffer."""
    global _client, _atexit_registered, _early_buffer_enabled
    clean_url = (url or "").strip()
    clean_key = (api_key or "").strip()

    with _client_lock:
        old_client = _client
        _client = None

    if old_client is not None:
        old_client.close(timeout=1.5)

    if not clean_url or not clean_key:
        discard_early_buffer()
        return

    prefixes = tuple(os.path.normpath(p) for p in (in_app_prefixes or ()))
    new_client = _TraceBoxClient(
        url=clean_url,
        api_key=clean_key,
        environment=environment,
        release=release,
        platform=platform,
        in_app_prefixes=prefixes,
        timeout=timeout,
        max_queue_size=max_queue_size,
        max_retries=max_retries,
        retry_backoff=retry_backoff,
        dedup_window_seconds=dedup_window_seconds,
    )

    with _client_lock:
        _client = new_client
        if not _atexit_registered:
            atexit.register(_shutdown_atexit)
            _atexit_registered = True

    # Drain any buffered early-startup events into the newly initialized client
    with _early_buffer_lock:
        _early_buffer_enabled = False
        buffered = list(_early_buffer)
        _early_buffer.clear()

    for payload, dedup_key in buffered:
        payload.setdefault("environment", new_client.environment)
        if not payload.get("release"):
            payload["release"] = new_client.release
        if not payload.get("platform"):
            payload["platform"] = new_client.platform
        new_client.enqueue(payload, dedup_key=dedup_key)


def get_stats() -> dict[str, int]:
    """Return runtime delivery statistics (queued, sent, dropped, failed, retried)."""
    client = _client
    if client is None:
        with _early_buffer_lock:
            buf_len = len(_early_buffer)
        return {"queued": buf_len, "sent": 0, "dropped": 0, "failed": 0, "retried": 0}
    return client.stats()


def _is_in_app(filename: str, prefixes: tuple[str, ...]) -> bool:
    norm = os.path.normpath(filename)
    if prefixes:
        return any(norm.startswith(p) for p in prefixes)
    lower = norm.lower().replace("\\", "/")
    if "/site-packages/" in lower or "/dist-packages/" in lower or "/lib/python" in lower:
        return False
    return True


def _extract_stacktrace(exc: BaseException, prefixes: tuple[str, ...]) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    tb = exc.__traceback__
    if tb is None:
        return frames
    for summary in traceback.extract_tb(tb):
        line = summary.line or linecache.getline(summary.filename, summary.lineno).strip() or None
        frames.append(
            {
                "filename": summary.filename,
                "function": summary.name,
                "lineno": summary.lineno,
                "context_line": line,
                "in_app": _is_in_app(summary.filename, prefixes),
            }
        )
    return frames


def _merge_context(
    request: dict[str, Any] | None,
    tags: dict[str, str] | None,
    extra: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, str] | None, dict[str, Any] | None]:
    req_ctx = request if request is not None else _request_ctx_var.get()
    merged_tags: dict[str, str] = {}
    merged_extra: dict[str, Any] = {}

    dom = _domain_ctx_var.get()
    if dom:
        for k in ("facility_id", "generator_id", "operation"):
            if dom.get(k) is not None:
                merged_tags[k] = str(dom[k])[:128]
        for k, v in dom.items():
            if k not in ("facility_id", "generator_id", "operation") and v is not None:
                merged_extra[k] = v

    if req_ctx and req_ctx.get("request_id"):
        merged_tags.setdefault("request_id", str(req_ctx["request_id"])[:64])

    if tags:
        for k, v in tags.items():
            if v is not None:
                merged_tags[str(k)[:64]] = str(v)[:256]

    if extra:
        merged_extra.update(extra)

    return req_ctx, (merged_tags or None), (merged_extra or None)


def _enqueue_or_buffer(payload: dict[str, Any], *, dedup_key: str | None = None) -> bool:
    client = _client
    if client is not None:
        return client.enqueue(payload, dedup_key=dedup_key)
    with _early_buffer_lock:
        if _early_buffer_enabled:
            _early_buffer.append((payload, dedup_key))
            return True
    return False


def _build_dedup_key(
    *,
    level: str,
    exc_type: str | None,
    message: str,
    top_frame: str | None,
    request_path: str | None,
    logger_name: str | None,
) -> str:
    return "|".join(
        [
            level,
            exc_type or "",
            message.strip()[:160],
            top_frame or "",
            request_path or "",
            logger_name or "",
        ]
    )


def capture_exception(
    exc: BaseException | None = None,
    *,
    level: str = "error",
    request: dict[str, Any] | None = None,
    user: dict[str, Any] | None = None,
    tags: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
    breadcrumbs: list[dict[str, Any]] | None = None,
    fingerprint: list[str] | None = None,
    culprit: str | None = None,
    _dedup_override: str | None = None,
) -> str | None:
    """Capture an exception and enqueue (or early-buffer) it for background delivery."""
    client = _client
    if client is None and not _early_buffer_enabled:
        return None

    if exc is None:
        _, active_exc, _ = sys.exc_info()
        if active_exc is None:
            return None
        exc = active_exc

    # Prevent middleware + logger.exception() from emitting two events for the same exception instance
    already_id = getattr(exc, "_tracebox_event_id", None)
    if already_id:
        return str(already_id)

    prefixes = client.in_app_prefixes if client is not None else ()
    frames = _extract_stacktrace(exc, prefixes)
    top_frame = f"{frames[-1]['filename']}:{frames[-1]['function']}:{frames[-1]['lineno']}" if frames else None

    req_ctx, merged_tags, merged_extra = _merge_context(request, tags, extra)
    event_id = str(uuid.uuid4())
    exc_type = type(exc).__name__
    message = str(exc) or exc_type

    payload: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": level,
        "environment": client.environment if client else "production",
        "release": client.release if client else None,
        "platform": client.platform if client else "python",
        "exception_type": exc_type,
        "message": message,
        "culprit": culprit,
        "stacktrace": frames or None,
        "request": req_ctx,
        "user": user,
        "tags": merged_tags,
        "extra": merged_extra,
        "breadcrumbs": breadcrumbs,
        "fingerprint": fingerprint,
    }

    dedup_key = _dedup_override or _build_dedup_key(
        level=level,
        exc_type=exc_type,
        message=message,
        top_frame=top_frame,
        request_path=(req_ctx or {}).get("path"),
        logger_name=(merged_tags or {}).get("logger"),
    )

    if _enqueue_or_buffer(payload, dedup_key=dedup_key):
        try:
            setattr(exc, "_tracebox_event_id", event_id)
        except Exception:  # noqa: S110 — SDK invariant: never raise into host app
            pass
        return event_id
    return None


def capture_message(
    message: str,
    *,
    level: str = "info",
    request: dict[str, Any] | None = None,
    user: dict[str, Any] | None = None,
    tags: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
    fingerprint: list[str] | None = None,
    culprit: str | None = None,
    stacktrace: list[dict[str, Any]] | None = None,
    _dedup_override: str | None = None,
) -> str | None:
    client = _client
    if client is None and not _early_buffer_enabled:
        return None

    req_ctx, merged_tags, merged_extra = _merge_context(request, tags, extra)
    event_id = str(uuid.uuid4())
    msg_str = str(message)
    payload: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": level,
        "environment": client.environment if client else "production",
        "release": client.release if client else None,
        "platform": client.platform if client else "python",
        "message": msg_str,
        "culprit": culprit,
        "stacktrace": stacktrace,
        "request": req_ctx,
        "user": user,
        "tags": merged_tags,
        "extra": merged_extra,
        "fingerprint": fingerprint,
    }
    dedup_key = _dedup_override or _build_dedup_key(
        level=level,
        exc_type=None,
        message=msg_str,
        top_frame=culprit,
        request_path=(req_ctx or {}).get("path"),
        logger_name=(merged_tags or {}).get("logger"),
    )
    if _enqueue_or_buffer(payload, dedup_key=dedup_key):
        return event_id
    return None


def flush(timeout: float = 3.0) -> bool:
    client = _client
    if client is not None:
        return client.flush(timeout=timeout)
    return True


def close(timeout: float = 3.0) -> bool:
    """Gracefully stop intake, flush remaining events within timeout, and stop sender."""
    global _client
    discard_early_buffer()
    with _client_lock:
        client = _client
        _client = None
    if client is not None:
        return client.close(timeout=timeout)
    return True


class TraceBoxLoggingHandler(logging.Handler):
    """Python logging.Handler forwarding WARNING/ERROR/CRITICAL & logger.exception() to TraceBox.

    Guards strictly against recursion:
    - Ignores records from tracebox/tracebox.sdk loggers.
    - Ignores records emitted from the background sender thread.
    - Uses a thread-local re-entrancy guard.
    - Never blocks the asyncio event loop (non-blocking queue enqueue).
    """

    def __init__(self, level: int = logging.WARNING) -> None:
        super().__init__(level=level)

    def _should_ignore(self, record: logging.LogRecord) -> bool:
        if getattr(_in_handler, "active", False):
            return True
        if threading.current_thread().name == _SENDER_THREAD_NAME:
            return True
        name = (record.name or "").strip().lower()
        for prefix in _IGNORED_LOGGER_PREFIXES:
            if name == prefix or name.startswith(prefix + "."):
                return True
        # Respect explicit opt-out via extra={"tracebox_skip": True}
        if getattr(record, "tracebox_skip", False):
            return True
        return False

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < self.level or self._should_ignore(record):
            return
        if _client is None and not _early_buffer_enabled:
            return

        _in_handler.active = True
        try:
            tb_level = _LOGGING_LEVEL_MAP.get(record.levelno)
            if tb_level is None:
                if record.levelno >= logging.CRITICAL:
                    tb_level = "fatal"
                elif record.levelno >= logging.ERROR:
                    tb_level = "error"
                elif record.levelno >= logging.WARNING:
                    tb_level = "warning"
                else:
                    return

            formatted_msg = self.format(record) if self.formatter else record.getMessage()
            culprit = f"{record.module}:{record.funcName}" if record.funcName else record.module

            tags: dict[str, str] = {
                "logger": record.name[:64],
                "module": record.module[:64],
                "source": "python-logging",
            }
            extra: dict[str, Any] = {
                "logger": record.name,
                "module": record.module,
                "function": record.funcName,
                "lineno": record.lineno,
                "pathname": record.pathname,
            }

            # Pull optional structured domain attributes passed via logger.*(..., extra={...})
            for field in ("facility_id", "generator_id", "operation", "component", "action"):
                val = getattr(record, field, None)
                if val is not None:
                    tags[field] = str(val)[:128]
                    extra[field] = val

            exc_obj: BaseException | None = None
            if record.exc_info and isinstance(record.exc_info, tuple) and record.exc_info[1] is not None:
                exc_obj = record.exc_info[1]

            if exc_obj is not None:
                # Include formatted log message alongside exception details when informative
                if formatted_msg and formatted_msg != str(exc_obj):
                    extra["log_message"] = formatted_msg[:2048]
                capture_exception(
                    exc_obj,
                    level=tb_level,
                    tags=tags,
                    extra=extra,
                    culprit=culprit,
                )
            else:
                # Synthetic single-frame stack location + stable log-template fingerprint
                # so distinct log messages in the same function never collapse into one Issue
                loc_frame = [
                    {
                        "filename": record.pathname or record.filename,
                        "function": record.funcName or "<module>",
                        "lineno": int(record.lineno or 0),
                        "in_app": _is_in_app(
                            record.pathname or record.filename,
                            _client.in_app_prefixes if _client else (),
                        ),
                    }
                ]
                fp_msg = _normalize_log_fingerprint_msg(
                    str(record.msg) if record.msg else formatted_msg
                )
                capture_message(
                    formatted_msg or f"{record.levelname} in {culprit}",
                    level=tb_level,
                    tags=tags,
                    extra=extra,
                    culprit=culprit,
                    stacktrace=loc_frame,
                    fingerprint=["log", record.name[:64], culprit[:120], fp_msg],
                )
        except Exception:  # noqa: S110 — SDK invariant: never crash host logging
            # Never crash host logging
            pass
        finally:
            _in_handler.active = False


def install_logging(level: int = logging.WARNING) -> TraceBoxLoggingHandler:
    """Attach a single idempotent TraceBoxLoggingHandler to the Python root logger."""
    global _logging_handler
    root = logging.getLogger()
    if _logging_handler is not None and _logging_handler in root.handlers:
        _logging_handler.setLevel(level)
        return _logging_handler
    handler = TraceBoxLoggingHandler(level=level)
    root.addHandler(handler)
    _logging_handler = handler
    return handler


class TraceBoxASGIMiddleware:
    """ASGI middleware for FastAPI / Starlette capturing unhandled exceptions & request context."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers: dict[str, str] = {}
        request_id: str | None = None
        for raw_k, raw_v in scope.get("headers") or ():
            k = raw_k.decode("latin-1").lower()
            v = raw_v.decode("latin-1")
            if k in ("x-request-id", "x-correlation-id") and v.strip():
                request_id = v.strip()[:64]
            headers[k] = _REDACTED if k in _SENSITIVE_HEADERS else scrub_string(v, max_len=512)

        if not request_id:
            request_id = uuid.uuid4().hex[:16]

        raw_qs = (scope.get("query_string") or b"").decode("latin-1")
        safe_qs = scrub_query_string(raw_qs)
        path = str(scope.get("path") or "/")
        req_ctx = {
            "request_id": request_id,
            "method": scope.get("method"),
            "path": path,
            "url": f"{path}?{safe_qs}" if safe_qs else path,
            "query_string": safe_qs,
            "headers": headers,
        }

        ctx_token = _request_ctx_var.set(req_ctx)
        try:
            await self.app(scope, receive, send)
        except Exception as exc:
            capture_exception(exc, request=req_ctx, tags={"source": "asgi-middleware"})
            raise
        finally:
            _request_ctx_var.reset(ctx_token)


def install_fastapi(app: Any) -> None:
    """Attach TraceBox ASGI middleware to a FastAPI/Starlette app."""
    app.add_middleware(TraceBoxASGIMiddleware)
