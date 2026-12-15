from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_session_factory
from app.models import ProjectWebhook
from app.services.security import decrypt_secret

logger = logging.getLogger("tracebox.webhooks")

VALID_WEBHOOK_EVENTS: frozenset[str] = frozenset({"new_issue", "regression"})


def _is_blocked_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_webhook_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate webhook URL against SSRF (blocks localhost, private, link-local & metadata IPs)."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Webhook URL must start with http:// or https://")
    if not parsed.hostname:
        raise ValueError("Webhook URL must contain a valid hostname")
    if parsed.username or parsed.password:
        raise ValueError("Webhook URL must not contain embedded credentials")

    host = parsed.hostname.strip().lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("Webhook hostname is not allowed (SSRF protection)")

    # Direct IP literal check
    try:
        ipaddress.ip_address(host)
        if _is_blocked_ip(host):
            raise ValueError("Webhook target IP address is private or reserved (SSRF protection)")
        return cleaned
    except ValueError as exc:
        if "SSRF protection" in str(exc):
            raise

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"Could not resolve webhook hostname '{host}'") from exc
        if not infos:
            raise ValueError(f"No DNS records found for '{host}'")
        for info in infos:
            ip_addr = info[4][0]
            if _is_blocked_ip(ip_addr):
                raise ValueError("Webhook hostname resolves to a private or reserved IP (SSRF protection)")

    return cleaned


def sign_webhook_payload(secret: str, timestamp: int, body_bytes: bytes) -> str:
    mac = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + body_bytes,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={mac}"


async def send_single_webhook(
    db: AsyncSession,
    webhook: ProjectWebhook,
    *,
    event_type: str,
    payload: dict[str, Any],
) -> tuple[bool, int | None, str | None]:
    """Deliver a single signed webhook POST without following redirects."""
    try:
        url = await asyncio.to_thread(validate_webhook_url, webhook.url, resolve_dns=True)
    except ValueError as exc:
        return False, None, str(exc)

    body_bytes = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    ts = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "TraceBox-Webhook/0.7.0",
        "X-TraceBox-Event": event_type,
        "X-TraceBox-Timestamp": str(ts),
    }

    if webhook.secret_encrypted:
        settings = get_settings()
        raw_secret = decrypt_secret(webhook.secret_encrypted, settings.secret_key)
        if raw_secret:
            headers["X-TraceBox-Signature"] = sign_webhook_payload(raw_secret, ts, body_bytes)

    status_code: int | None = None
    error_msg: str | None = None
    ok = False
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            resp = await client.post(url, content=body_bytes, headers=headers)
            status_code = resp.status_code
            ok = 200 <= resp.status_code < 300
            if not ok:
                error_msg = f"HTTP {resp.status_code}"
    except Exception as exc:
        error_msg = str(exc)[:300]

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
    except Exception:
        logger.debug("Webhook background dispatch failed for project %s", project_id, exc_info=True)


def schedule_webhook_dispatch(project_id: int, event_type: str, payload: dict[str, Any]) -> None:
    """Fire-and-forget async dispatch so ingest never blocks on slow webhooks."""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_dispatch_worker(project_id, event_type, payload))
    except RuntimeError:
        pass
