from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LoginAttempt, RevokedToken
from app.services.redis_store import get_redis

logger = logging.getLogger("tracebox.auth_security")

LOGIN_WINDOW_SECONDS = 900       # 15 min
LOGIN_IP_MAX_ATTEMPTS = 10       # per IP+username
LOGIN_ACCT_MAX_ATTEMPTS = 20     # distributed attack guard per account
LOGIN_LOCKOUT_SECONDS = 900      # 15 min lockout


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _dual_lock_keys(ip: str, username: str) -> tuple[str, str]:
    u = username.strip().lower()[:64]
    return f"ip:{ip[:48]}:{u}", f"acct:{u}"


async def check_login_lockout(db: AsyncSession, ip: str, username: str) -> None:
    now = datetime.now(timezone.utc)
    keys = _dual_lock_keys(ip, username)
    rows = (
        await db.execute(select(LoginAttempt).where(LoginAttempt.lock_key.in_(keys)))
    ).scalars().all()
    for row in rows:
        locked_until = _to_utc(row.locked_until)
        if locked_until and locked_until > now:
            retry_after = max(1, int((locked_until - now).total_seconds()))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )


async def record_login_failure(db: AsyncSession, ip: str, username: str) -> None:
    now = datetime.now(timezone.utc)
    ip_key, acct_key = _dual_lock_keys(ip, username)
    limits = [(ip_key, LOGIN_IP_MAX_ATTEMPTS), (acct_key, LOGIN_ACCT_MAX_ATTEMPTS)]

    for lock_key, max_attempts in limits:
        row = (
            await db.execute(select(LoginAttempt).where(LoginAttempt.lock_key == lock_key))
        ).scalar_one_or_none()
        if row is None:
            row = LoginAttempt(
                lock_key=lock_key,
                attempts=1,
                window_started_at=now,
                locked_until=None,
            )
            db.add(row)
        else:
            win_start = _to_utc(row.window_started_at) or now
            if (now - win_start).total_seconds() > LOGIN_WINDOW_SECONDS:
                row.attempts = 1
                row.window_started_at = now
                row.locked_until = None
            else:
                row.attempts += 1
            if row.attempts >= max_attempts:
                row.locked_until = now + timedelta(seconds=LOGIN_LOCKOUT_SECONDS)
    await db.commit()


async def clear_login_failures(db: AsyncSession, ip: str, username: str) -> None:
    keys = _dual_lock_keys(ip, username)
    await db.execute(delete(LoginAttempt).where(LoginAttempt.lock_key.in_(keys)))
    await db.commit()


async def revoke_token(db: AsyncSession, jti: str, expires_at: datetime) -> None:
    if not jti:
        return
    exp_utc = _to_utc(expires_at) or (datetime.now(timezone.utc) + timedelta(days=7))
    existing = (
        await db.execute(select(RevokedToken).where(RevokedToken.jti == jti))
    ).scalar_one_or_none()
    if existing is None:
        db.add(RevokedToken(jti=jti, expires_at=exp_utc))
        await db.commit()

    redis_client = get_redis()
    if redis_client is not None:
        ttl = max(60, int((exp_utc - datetime.now(timezone.utc)).total_seconds()))
        try:
            await redis_client.setex(f"tracebox:revoked:{jti}", ttl, "1")
        except Exception as exc:
            logger.debug("Redis token revocation cache failed: %s", exc)


async def is_token_revoked(db: AsyncSession, jti: str | None) -> bool:
    if not jti:
        return False
    redis_client = get_redis()
    if redis_client is not None:
        try:
            if await redis_client.exists(f"tracebox:revoked:{jti}"):
                return True
        except Exception as exc:
            logger.debug("Redis token revocation lookup failed: %s", exc)
    row = (
        await db.execute(select(RevokedToken.jti).where(RevokedToken.jti == jti))
    ).scalar_one_or_none()
    return row is not None


async def purge_expired_security_records(db: AsyncSession) -> int:
    now = datetime.now(timezone.utc)
    stale_window = now - timedelta(seconds=LOGIN_WINDOW_SECONDS * 2)
    r1 = await db.execute(delete(RevokedToken).where(RevokedToken.expires_at < now))
    r2 = await db.execute(
        delete(LoginAttempt).where(
            LoginAttempt.window_started_at < stale_window,
            (LoginAttempt.locked_until.is_(None)) | (LoginAttempt.locked_until < now),
        )
    )
    deleted = (r1.rowcount or 0) + (r2.rowcount or 0)
    if deleted > 0:
        await db.commit()
    return deleted
