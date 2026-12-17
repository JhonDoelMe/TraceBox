from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import time
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_session_factory
from app.models import ProjectWebhook
from app.services.security import decrypt_secret

logger = logging.getLogger("tracebox.webhooks")

VALID_WEBHOOK_EVENTS: frozenset[str] = frozenset({"new_issue", "regression"})
DEFAULT_WEBHOOK_MAX_ATTEMPTS = 3
DEFAULT_WEBHOOK_BACKOFF_BASE = 1.0  # seconds: 1s, 2s between retries

# Tracked background tasks so Python GC never drops in-flight deliveries and shutdown drains cleanly
_pending_tasks: set[asyncio.Task[Any]] = set()


def _is_blocked_ip(ip_str: str) -> bool:
    """Return True if an IPv4/IPv6 address is non-global, private, loopback, link-local, or reserved."""
    try:
        ip_obj = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return True

    # Unwrap IPv4-mapped IPv6 (e.g. ::ffff:127.0.0.1), 6to4, and Teredo tunnels
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            return _is_blocked_ip(str(ip_obj.ipv4_mapped))
        if ip_obj.sixtofour is not None and _is_blocked_ip(str(ip_obj.sixtofour)):
            return True
        if ip_obj.teredo is not None:
            server_ip, client_ip = ip_obj.teredo
            if _is_blocked_ip(str(server_ip)) or _is_blocked_ip(str(client_ip)):
                return True

    if not ip_obj.is_global:
        return True

    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_and_resolve_webhook_url(
    url: str,
    *,
    resolve_dns: bool = True,
    https_only: bool = False,
) -> tuple[str, str, list[str]]:
    """Validate webhook URL against SSRF and return (cleaned_url, hostname, verified_ips).

    Blocks localhost, private, loopback, link-local, CGNAT, IPv4-mapped IPv6, and reserved IPs.
    Every single DNS answer (IPv4 and IPv6) must be globally routable; fails closed on any blocked IP.
    """
    cleaned = (url or "").strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError("Webhook URL contains illegal control characters")

    parsed = urlparse(cleaned)
    allowed_schemes = ("https",) if https_only else ("http", "https")
    if parsed.scheme not in allowed_schemes:
        expected = "https://" if https_only else "http:// or https://"
        raise ValueError(f"Webhook URL must start with {expected}")
    if not parsed.hostname:
        raise ValueError("Webhook URL must contain a valid hostname")
    if parsed.username or parsed.password:
        raise ValueError("Webhook URL must not contain embedded credentials")

    host = parsed.hostname.strip().lower().rstrip(".")
    if not host:
        raise ValueError("Webhook URL must contain a valid hostname")
    if (
        host in ("localhost", "localhost.localdomain", "metadata.google.internal")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".localhost")
    ):
        raise ValueError("Webhook hostname is not allowed (SSRF protection)")

    # Direct IP literal check
    try:
        ip_obj = ipaddress.ip_address(host)
        if _is_blocked_ip(str(ip_obj)):
            raise ValueError("Webhook target IP address is private or reserved (SSRF protection)")
        return cleaned, host, [str(ip_obj)]
    except ValueError as exc:
        if "SSRF protection" in str(exc):
            raise

    verified_ips: list[str] = []
    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"Could not resolve webhook hostname '{host}'") from exc
        if not infos:
            raise ValueError(f"No DNS records found for '{host}'")

        seen: set[str] = set()
        for info in infos:
            ip_addr = str(info[4][0])
            if _is_blocked_ip(ip_addr):
                raise ValueError("Webhook hostname resolves to a private or reserved IP (SSRF protection)")
            if ip_addr not in seen:
                seen.add(ip_addr)
                verified_ips.append(ip_addr)

    return cleaned, host, verified_ips


def validate_webhook_url(url: str, *, resolve_dns: bool = True, https_only: bool = False) -> str:
    """Validate webhook URL against SSRF (backward-compatible helper returning cleaned URL)."""
    cleaned, _host, _ips = validate_and_resolve_webhook_url(
        url, resolve_dns=resolve_dns, https_only=https_only
    )
    return cleaned


class _PinnedIPNetworkBackend(httpcore.AnyIOBackend):
    """Network backend that pins TCP connections to a pre-validated IP address.

    Prevents DNS rebinding (TOCTOU) completely: httpcore never re-resolves DNS during
    TCP connect, while preserving the original hostname for HTTP Host and TLS SNI/certificate
    hostname verification.
    """

    def __init__(self, expected_host: str, pinned_ip: str) -> None:
        super().__init__()
        self._expected_host = expected_host.lower().rstrip(".")
        self._pinned_ip = pinned_ip

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        normalized = host.strip().lower().rstrip(".")
        if normalized != self._expected_host:
            raise ValueError(f"Unexpected connection host '{host}' (SSRF protection)")
        if _is_blocked_ip(self._pinned_ip):
            raise ValueError("Pinned IP is private or reserved (SSRF protection)")
        return await super().connect_tcp(
            self._pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


def _build_pinned_transport(expected_host: str, pinned_ip: str) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(verify=True, http2=False, retries=0)
    transport._pool._network_backend = _PinnedIPNetworkBackend(expected_host, pinned_ip)
    return transport


def sign_webhook_payload(secret: str, timestamp: int, body_bytes: bytes) -> str:
    mac = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + body_bytes,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={mac}"


def _is_retryable_status(status_code: int | None) -> bool:
    return status_code is None or status_code == 429 or status_code >= 500


async def send_single_webhook(
    db: AsyncSession,
    webhook: ProjectWebhook,
    *,
    event_type: str,
    payload: dict[str, Any],
    max_attempts: int = DEFAULT_WEBHOOK_MAX_ATTEMPTS,
    backoff_base: float = DEFAULT_WEBHOOK_BACKOFF_BASE,
    delivery_id: str | None = None,
) -> tuple[bool, int | None, str | None]:
    """Deliver a single signed webhook POST using IP-pinned DNS-rebinding-safe transport.

    - Never follows redirects (3xx is treated as failure).
    - Retries transient 5xx/429/network errors with exponential backoff and stable X-TraceBox-Delivery ID.
    - Re-validates DNS/IP before each retry attempt and pins the verified IP to the TCP socket.
    """
    body_bytes = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    deliv_id = delivery_id or str(uuid.uuid4())

    raw_secret: str | None = None
    if webhook.secret_encrypted:
        settings = get_settings()
        raw_secret = decrypt_secret(webhook.secret_encrypted, settings.secret_key)

    attempts = max(1, max_attempts)
    status_code: int | None = None
    error_msg: str | None = None
    ok = False

    for attempt in range(1, attempts + 1):
        try:
            url, expected_host, verified_ips = await asyncio.to_thread(
                validate_and_resolve_webhook_url, webhook.url, resolve_dns=True
            )
        except ValueError as exc:
            # SSRF / invalid URL is permanent — never retry
            error_msg = str(exc)
            status_code = None
            ok = False
            break

        if not verified_ips:
            error_msg = "No verified destination IP resolved"
            ok = False
            break

        ts = int(time.time())
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "TraceBox-Webhook/0.8.4",
            "X-TraceBox-Event": event_type,
            "X-TraceBox-Delivery": deliv_id,
            "X-TraceBox-Timestamp": str(ts),
        }
        if raw_secret:
            headers["X-TraceBox-Signature"] = sign_webhook_payload(raw_secret, ts, body_bytes)

        # Try verified IPs for this attempt (without any secondary DNS resolution)
        last_exc: Exception | None = None
        for pinned_ip in verified_ips:
            transport = _build_pinned_transport(expected_host, pinned_ip)
            try:
                async with httpx.AsyncClient(
                    transport=transport,
                    timeout=5.0,
                    follow_redirects=False,
                ) as client:
                    resp = await client.post(url, content=body_bytes, headers=headers)
                    status_code = resp.status_code
                    if 200 <= resp.status_code < 300:
                        ok = True
                        error_msg = None
                    elif 300 <= resp.status_code < 400:
                        ok = False
                        error_msg = f"HTTP {resp.status_code} (redirects disabled for SSRF protection)"
                    else:
                        ok = False
                        error_msg = f"HTTP {resp.status_code}"
                    last_exc = None
                    break
            except Exception as exc:
                last_exc = exc
                status_code = None
                error_msg = str(exc)[:300]
                ok = False

        if ok:
            break
        # Do not retry non-retryable 3xx/4xx responses (except 429)
        if last_exc is None and not _is_retryable_status(status_code):
            break
        if attempt < attempts and backoff_base > 0:
            await asyncio.sleep(backoff_base * (2 ** (attempt - 1)))

    webhook.last_status_code = status_code
    webhook.last_triggered_at = datetime.now(timezone.utc)
    await db.commit()
    return ok, status_code, error_msg


async def _dispatch_worker(project_id: int, event_type: str, payload: dict[str, Any]) -> None:
    try:
        factory = get_session_factory()
        async with factory() as db:
            hooks = (
                await db.execute(
                    select(ProjectWebhook).where(
                        ProjectWebhook.project_id == project_id,
                        ProjectWebhook.is_active.is_(True),
                    )
                )
            ).scalars().all()
            for hook in hooks:
                subscribed = {e.strip().lower() for e in (hook.events_csv or "").split(",") if e.strip()}
                if event_type in subscribed:
                    await send_single_webhook(db, hook, event_type=event_type, payload=payload)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("Webhook background dispatch failed for project %s", project_id, exc_info=True)


def schedule_webhook_dispatch(project_id: int, event_type: str, payload: dict[str, Any]) -> None:
    """Schedule tracked async dispatch so ingest never blocks and shutdown drains cleanly."""
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(_dispatch_worker(project_id, event_type, payload))
        _pending_tasks.add(task)
        task.add_done_callback(_pending_tasks.discard)
    except RuntimeError:
        pass


async def drain_webhook_tasks(timeout: float = 5.0) -> None:
    """Wait briefly for in-flight webhook tasks during graceful shutdown."""
    if not _pending_tasks:
        return
    snapshot = list(_pending_tasks)
    try:
        await asyncio.wait_for(asyncio.gather(*snapshot, return_exceptions=True), timeout=timeout)
    except asyncio.TimeoutError:
        for task in snapshot:
            if not task.done():
                task.cancel()
        await asyncio.gather(*snapshot, return_exceptions=True)
