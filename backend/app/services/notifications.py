from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_session_factory
from app.models import InstanceSetting, Notification, Project, PushSubscription, User, utcnow
from app.services.redis_store import get_redis
from app.services.security import decrypt_secret, encrypt_secret
from app.services.settings import get_effective_settings
from app.services.webhooks import validate_webhook_url

logger = logging.getLogger("tracebox.notifications")

_VAPID_PUB_KEY = "_vapid_public_key"
_VAPID_PRIV_ENC_KEY = "_vapid_private_key_enc"
_MAX_COOLDOWN_ENTRIES = 5000

_LEVEL_RANK: dict[str, int] = {
    "debug": 0,
    "info": 1,
    "warning": 2,
    "error": 3,
    "fatal": 4,
}

# In-memory anti-spam cooldown per (issue_id, event_type) -> expiry monotonic timestamp
_COOLDOWN_CACHE: dict[tuple[int, str], float] = {}
_pending_push_tasks: set[asyncio.Task[Any]] = set()


def reset_notification_cooldown() -> None:
    _COOLDOWN_CACHE.clear()


async def drain_notification_tasks(timeout: float = 5.0) -> None:
    """Wait briefly for in-flight Web Push jobs during graceful shutdown."""
    if not _pending_push_tasks:
        return
    snapshot = list(_pending_push_tasks)
    try:
        await asyncio.wait_for(asyncio.gather(*snapshot, return_exceptions=True), timeout=timeout)
    except asyncio.TimeoutError:
        for task in snapshot:
            if not task.done():
                task.cancel()
        await asyncio.gather(*snapshot, return_exceptions=True)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _generate_vapid_keypair() -> tuple[str, str]:
    """Generate an ECDSA P-256 VAPID keypair (base64url public key + PKCS8 PEM private key)."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return _b64url(pub_bytes), priv_pem


async def get_or_create_vapid_keys(db: AsyncSession) -> tuple[str, str]:
    """Return (public_b64url, private_pem), auto-generating & persisting encrypted keys in DB."""
    settings = get_settings()
    rows = (
        await db.execute(
            select(InstanceSetting).where(InstanceSetting.key.in_([_VAPID_PUB_KEY, _VAPID_PRIV_ENC_KEY]))
        )
    ).scalars().all()
    by_key = {r.key: r.value for r in rows}

    pub = str(by_key.get(_VAPID_PUB_KEY) or "").strip()
    enc_priv = str(by_key.get(_VAPID_PRIV_ENC_KEY) or "").strip()
    if pub and enc_priv:
        priv = decrypt_secret(enc_priv, settings.secret_key)
        if priv:
            return pub, priv

    pub, priv = _generate_vapid_keypair()
    enc_priv = encrypt_secret(priv, settings.secret_key)
    now = utcnow()
    for k, v in ((_VAPID_PUB_KEY, pub), (_VAPID_PRIV_ENC_KEY, enc_priv)):
        existing = (
            await db.execute(select(InstanceSetting).where(InstanceSetting.key == k))
        ).scalar_one_or_none()
        if existing is None:
            db.add(InstanceSetting(key=k, value=v, updated_at=now))
        else:
            existing.value = v
            existing.updated_at = now
    await db.commit()
    return pub, priv


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.strip().encode("utf-8")).hexdigest()


async def _should_notify(event_type: str, level: str, issue_id: int) -> bool:
    cfg = get_effective_settings()
    if not bool(cfg.get("notify_enabled", True)):
        return False
    if event_type == "new_issue" and not bool(cfg.get("notify_new_issue", True)):
        return False
    if event_type == "regression" and not bool(cfg.get("notify_regression", True)):
        return False

    min_level = str(cfg.get("notify_min_level") or "error").lower()
    if _LEVEL_RANK.get(level.lower(), 3) < _LEVEL_RANK.get(min_level, 3):
        return False

    cooldown = int(cfg.get("notify_cooldown_seconds", 60))
    if cooldown > 0:
        # Use Redis atomic NX+EX when connected so multi-worker deployments share cooldown state
        redis_client = get_redis()
        if redis_client is not None:
            try:
                rkey = f"tracebox:notify_cd:{issue_id}:{event_type}"
                acquired = await redis_client.set(rkey, "1", ex=cooldown, nx=True)
                return bool(acquired)
            except Exception as exc:
                logger.debug("Redis notify cooldown fallback to memory: %s", exc)

        key = (issue_id, event_type)
        now_m = time.monotonic()
        # Evict expired entries if cache grows large
        if len(_COOLDOWN_CACHE) >= _MAX_COOLDOWN_ENTRIES:
            expired = [k for k, exp_ts in _COOLDOWN_CACHE.items() if exp_ts <= now_m]
            for k in expired:
                _COOLDOWN_CACHE.pop(k, None)
            if len(_COOLDOWN_CACHE) >= _MAX_COOLDOWN_ENTRIES:
                _COOLDOWN_CACHE.clear()
        expires_at = _COOLDOWN_CACHE.get(key)
        if expires_at is not None and expires_at > now_m:
            return False
        _COOLDOWN_CACHE[key] = now_m + cooldown
    return True


def _send_webpush_sync(
    subscription_info: dict[str, Any],
    payload_json: str,
    vapid_private_pem: str,
    vapid_sub: str,
) -> tuple[bool, int | None]:
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        logger.warning("pywebpush not installed; skipping Web Push delivery")
        return False, None

    # Re-validate endpoint against SSRF before outbound push delivery
    ep = str(subscription_info.get("endpoint") or "")
    try:
        validate_webhook_url(ep, resolve_dns=True, https_only=True)
    except ValueError as exc:
        logger.warning("Blocked Web Push delivery to unsafe endpoint: %s", exc)
        return False, None

    try:
        webpush(
            subscription_info=subscription_info,
            data=payload_json,
            vapid_private_key=vapid_private_pem,
            vapid_claims={"sub": vapid_sub},
            ttl=3600,
            timeout=5,
        )
        return True, 201
    except WebPushException as exc:
        code = exc.response.status_code if getattr(exc, "response", None) is not None else None
        logger.debug("WebPush delivery failed (status=%s): %s", code, exc)
        return False, code
    except Exception as exc:
        logger.debug("WebPush unexpected error: %s", exc)
        return False, None


async def dispatch_webpush_to_subscriptions(
    db: AsyncSession,
    *,
    user_ids: list[int] | None,
    title: str,
    body: str,
    url: str = "/",
    tag: str = "tracebox",
) -> tuple[int, int]:
    """Send Web Push notification to all subscriptions (or specific users). Returns (sent, failed)."""
    stmt = select(PushSubscription)
    if user_ids is not None:
        if not user_ids:
            return 0, 0
        stmt = stmt.where(PushSubscription.user_id.in_(user_ids))
    subs = list((await db.execute(stmt)).scalars().all())
    if not subs:
        return 0, 0

    _pub, priv_pem = await get_or_create_vapid_keys(db)
    cfg = get_effective_settings()
    email = str(cfg.get("contact_email") or "").strip()
    vapid_sub = f"mailto:{email}" if email and "@" in email else "mailto:admin@tracebox.local"

    payload_json = json.dumps(
        {
            "title": title[:140],
            "body": body[:240],
            "url": url,
            "tag": tag,
        },
        ensure_ascii=False,
    )

    sent = 0
    failed = 0
    stale_ids: list[int] = []
    for sub in subs:
        sub_info = {
            "endpoint": sub.endpoint,
            "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
        }
        ok, status_code = await asyncio.to_thread(
            _send_webpush_sync, sub_info, payload_json, priv_pem, vapid_sub
        )
        if ok:
            sent += 1
        else:
            failed += 1
            if status_code in (404, 410):
                stale_ids.append(sub.id)

    if stale_ids:
        await db.execute(delete(PushSubscription).where(PushSubscription.id.in_(stale_ids)))
        await db.commit()
    return sent, failed


async def _bg_push_job(user_ids: list[int], title: str, body: str, url: str, tag: str) -> None:
    try:
        factory = get_session_factory()
        async with factory() as session:
            await dispatch_webpush_to_subscriptions(
                session,
                user_ids=user_ids,
                title=title,
                body=body,
                url=url,
                tag=tag,
            )
    except Exception:
        logger.debug("Background Web Push job failed", exc_info=True)


async def notify_issue_event(
    db: AsyncSession,
    *,
    project_id: int,
    issue_id: int,
    event_type: str,
    level: str,
    issue_title: str,
    environment: str,
    release: str | None = None,
) -> int:
    """Create In-App notifications for active users and trigger background Web Push."""
    if not await _should_notify(event_type, level, issue_id):
        return 0

    proj = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    proj_name = proj.name if proj else f"Project #{project_id}"
    users = list((await db.execute(select(User).where(User.is_active.is_(True)))).scalars().all())
    if not users:
        return 0

    prefix = "🔁 Регресія" if event_type == "regression" else "🐞 Нова помилка"
    title = f"{prefix} [{level.upper()}] · {proj_name}"[:255]
    rel_part = f" · v{release}" if release else ""
    body = f"{issue_title[:180]} ({environment}{rel_part})"
    now = utcnow()

    for u in users:
        db.add(
            Notification(
                user_id=u.id,
                project_id=project_id,
                issue_id=issue_id,
                event_type=event_type,
                level=level,
                title=title,
                body=body,
                is_read=False,
                created_at=now,
            )
        )
    await db.commit()

    user_ids = [u.id for u in users]
    try:
        task = asyncio.create_task(
            _bg_push_job(
                user_ids=user_ids,
                title=title,
                body=body,
                url=f"/#issue-{issue_id}",
                tag=f"tbx-issue-{issue_id}",
            )
        )
        _pending_push_tasks.add(task)
        task.add_done_callback(_pending_push_tasks.discard)
    except RuntimeError:
        pass
    return len(user_ids)
