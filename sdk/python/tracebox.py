"""TraceBox Python micro-SDK (zero external dependencies).

Copy this single file into any Python/FastAPI project and initialize once on startup:

    import tracebox
    tracebox.init(
        url="https://tracebox.example.com",
        api_key="tbx_...",
        environment="production",
        release="1.0.0",
    )
    tracebox.install_fastapi(app)
"""
from __future__ import annotations

import atexit
import json
import linecache
import logging
import os
import queue
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("tracebox.sdk")

_SDK_USER_AGENT = "tracebox-python/0.8.2"
_REDACTED = "[REDACTED]"
_SENSITIVE_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-sentry-auth",
        "proxy-authorization",
    }
)
_SENSITIVE_KEY_PARTS = (
    "password", "passwd", "pwd", "secret", "token", "authorization",
    "cookie", "api_key", "apikey", "private_key", "access_key", "client_secret", "dsn",
)
_SCRUB_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.I),
    re.compile(r"\b(?:Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*", re.I),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\btbx_[A-Za-z0-9\-_]{16,}\b"),
    re.compile(r"\b\d{8,11}:AA[A-Za-z0-9_-]{28,}\b"),
    re.compile(r"\b(?:GOCSPX-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,})\b"),
)
_URL_CREDS_RE = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^:@/\s]{1,64}:)([^@/\s]{1,256})(@)", re.I)
_QUERY_SECRET_RE = re.compile(r"([?&](?:token|access_token|api_key|apikey|secret|password|sentry_key|sig)=)([^&#\s]+)", re.I)
_INLINE_KV_RE = re.compile(
    r"(\b(?:password|passwd|pwd|secret|api_key|apikey|access_token|refresh_token|client_secret|private_key)\b\s*[:=]\s*['\"]?)([^\s'\",;}{)\]]{4,})",
    re.I,
)


def _scrub_str(val: str) -> str:
    out = _URL_CREDS_RE.sub(rf"\1{_REDACTED}\3", val)
    out = _QUERY_SECRET_RE.sub(rf"\1{_REDACTED}", out)
    out = _INLINE_KV_RE.sub(rf"\1{_REDACTED}", out)
    for rx in _SCRUB_PATTERNS:
        out = rx.sub(_REDACTED, out)
    return out


def _scrub_obj(val: Any, depth: int = 0) -> Any:
    if depth >= 6 or val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        return _scrub_str(val)
    if isinstance(val, dict):
        res: dict[str, Any] = {}
        for k, v in val.items():
            ks = str(k)
            kl = ks.lower().replace("-", "_")
            if any(part in kl for part in _SENSITIVE_KEY_PARTS):
                res[ks] = _REDACTED
            else:
                res[ks] = _scrub_obj(v, depth + 1)
        return res
    if isinstance(val, (list, tuple)):
        return [_scrub_obj(i, depth + 1) for i in val[:100]]
    return _scrub_str(str(val))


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
        max_queue_size: int = 100,
        max_retries: int = 2,
        retry_backoff: float = 0.25,
    ) -> None:
        self.ingest_url = url.rstrip("/") + "/api/v1/ingest"
        self.api_key = api_key
        self.environment = environment
        self.release = release
        self.platform = platform
        self.in_app_prefixes = in_app_prefixes
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=max_queue_size)
        self._stop_event = threading.Event()
        self._worker = threading.Thread(
            target=self._run_worker, name="tracebox-sender", daemon=True
        )
        self._worker.start()

    def enqueue(self, payload: dict[str, Any]) -> bool:
        if self._stop_event.is_set():
            return False
        try:
            self._queue.put_nowait(payload)
            return True
        except queue.Full:
            return False

    def flush(self, timeout: float = 2.0) -> None:
        done = threading.Event()

        def _wait() -> None:
            self._queue.join()
            done.set()

        t = threading.Thread(target=_wait, daemon=True)
        t.start()
        done.wait(timeout=timeout)

    def close(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._worker.join(timeout=timeout)

    def _send(self, payload: dict[str, Any]) -> None:
        safe_payload = _scrub_obj(payload)
        data = json.dumps(safe_payload, ensure_ascii=False, default=str).encode("utf-8")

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
                    return
            except urllib.error.HTTPError as exc:
                # Retry only on 429 or 5xx; never retry 4xx client/auth errors
                retryable = exc.code == 429 or exc.code >= 500
                logger.debug("TraceBox HTTP %s (attempt %d/%d)", exc.code, attempt, attempts)
                if not retryable or attempt >= attempts:
                    return
            except Exception as exc:
                # Fail-safe: retry transient network errors, never crash host application
                logger.debug("TraceBox send failed (attempt %d/%d): %s", attempt, attempts, exc)
                if attempt >= attempts:
                    return

            if self.retry_backoff > 0:
                time.sleep(self.retry_backoff * (2 ** (attempt - 1)))

    def _run_worker(self) -> None:
        while True:
            try:
                payload = self._queue.get(timeout=0.2)
            except queue.Empty:
                if self._stop_event.is_set():
                    break
                continue
            try:
                self._send(payload)
            finally:
                self._queue.task_done()


_client: _TraceBoxClient | None = None
_atexit_registered = False


def _shutdown_atexit() -> None:
    if _client is not None:
        _client.close(timeout=2.0)


def init(
    *,
    url: str,
    api_key: str,
    environment: str = "production",
    release: str | None = None,
    platform: str = "python",
    in_app_prefixes: list[str] | tuple[str, ...] | None = None,
    timeout: float = 3.0,
    max_retries: int = 2,
    retry_backoff: float = 0.25,
) -> None:
    """Initialize global TraceBox client. No-op if url or api_key is empty."""
    global _client, _atexit_registered
    if _client is not None:
        _client.close(timeout=1.0)
        _client = None
    if not url or not api_key:
        return
    prefixes = tuple(os.path.normpath(p) for p in (in_app_prefixes or ()))
    _client = _TraceBoxClient(
        url=url,
        api_key=api_key,
        environment=environment,
        release=release,
        platform=platform,
        in_app_prefixes=prefixes,
        timeout=timeout,
        max_retries=max_retries,
        retry_backoff=retry_backoff,
    )
    if not _atexit_registered:
        atexit.register(_shutdown_atexit)
        _atexit_registered = True


def close(timeout: float = 2.0) -> None:
    """Flush pending events and stop the background worker thread."""
    global _client
    if _client is not None:
        _client.close(timeout=timeout)
        _client = None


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
) -> str | None:
    """Capture an exception and enqueue it for background delivery."""
    if _client is None:
        return None
    if exc is None:
        _, active_exc, _ = sys.exc_info()
        if active_exc is None:
            return None
        exc = active_exc

    event_id = str(uuid.uuid4())
    exc_type = type(exc).__name__
    message = str(exc) or exc_type
    payload: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": level,
        "environment": _client.environment,
        "release": _client.release,
        "platform": _client.platform,
        "exception_type": exc_type,
        "message": message,
        "stacktrace": _extract_stacktrace(exc, _client.in_app_prefixes),
        "request": request,
        "user": user,
        "tags": tags,
        "extra": extra,
        "breadcrumbs": breadcrumbs,
        "fingerprint": fingerprint,
    }
    _client.enqueue(payload)
    return event_id


def capture_message(
    message: str,
    *,
    level: str = "info",
    request: dict[str, Any] | None = None,
    user: dict[str, Any] | None = None,
    tags: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
    fingerprint: list[str] | None = None,
) -> str | None:
    if _client is None:
        return None
    event_id = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": level,
        "environment": _client.environment,
        "release": _client.release,
        "platform": _client.platform,
        "message": message,
        "request": request,
        "user": user,
        "tags": tags,
        "extra": extra,
        "fingerprint": fingerprint,
    }
    _client.enqueue(payload)
    return event_id


def flush(timeout: float = 2.0) -> None:
    if _client is not None:
        _client.flush(timeout=timeout)


class TraceBoxASGIMiddleware:
    """ASGI middleware for FastAPI / Starlette that captures unhandled exceptions."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        except Exception as exc:
            headers: dict[str, str] = {}
            for raw_k, raw_v in scope.get("headers") or ():
                k = raw_k.decode("latin-1").lower()
                if k in _SENSITIVE_HEADERS:
                    headers[k] = "[REDACTED]"
                else:
                    headers[k] = raw_v.decode("latin-1")
            req_ctx = {
                "method": scope.get("method"),
                "path": scope.get("path"),
                "query_string": (scope.get("query_string") or b"").decode("latin-1"),
                "headers": headers,
            }
            capture_exception(exc, request=req_ctx)
            raise


def install_fastapi(app: Any) -> None:
    """Attach TraceBox ASGI middleware to a FastAPI/Starlette app."""
    app.add_middleware(TraceBoxASGIMiddleware)
