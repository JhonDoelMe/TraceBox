from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import InstanceSetting, User, utcnow
from app.services.security import hash_password
from app.services.settings import ALLOWED_SETTING_KEYS, load_instance_settings

logger = logging.getLogger("tracebox.bootstrap")

INIT_SENTINEL_KEY = "_initial_admin_initialized"
_PG_SETUP_LOCK_ID = 847291045  # Stable app-scoped advisory lock key for PostgreSQL


async def is_instance_initialized(db: AsyncSession) -> bool:
    """Return True if at least one user exists or initial admin setup has completed."""
    user_count = (await db.execute(select(func.count(User.id)))).scalar_one()
    if user_count > 0:
        return True
    sentinel = (
        await db.execute(
            select(InstanceSetting.key).where(InstanceSetting.key == INIT_SENTINEL_KEY)
        )
    ).scalar_one_or_none()
    return sentinel is not None


async def create_initial_admin_atomic(
    db: AsyncSession,
    *,
    username: str,
    password: str,
    initial_settings: dict[str, Any] | None = None,
) -> User | None:
    """Atomically create the very first admin user (safe under concurrent requests & workers).

    Returns the created User if this caller won initialization, or None if already initialized.
    Works across both SQLite (WAL + BEGIN IMMEDIATE + PK sentinel) and PostgreSQL
    (advisory xact lock + PK sentinel).
    """
    if await is_instance_initialized(db):
        return None

    # End the read snapshot BEFORE hashing so we never hold a DB lock during bcrypt
    # (commit instead of rollback preserves already-loaded objects when expire_on_commit=False)
    await db.commit()

    clean_username = username.strip() or "admin"
    password_hash = await asyncio.to_thread(hash_password, password)

    dialect_name = db.bind.dialect.name if db.bind is not None else ""

    for attempt in range(4):
        try:
            if dialect_name == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            elif dialect_name == "postgresql":
                await db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _PG_SETUP_LOCK_ID})

            # Re-verify inside the serialized write transaction
            if await is_instance_initialized(db):
                await db.rollback()
                return None

            now = utcnow()
            # Primary-key sentinel enforces single-winner atomicity even across dialects
            db.add(InstanceSetting(key=INIT_SENTINEL_KEY, value="1", updated_at=now))
            admin = User(
                username=clean_username,
                password_hash=password_hash,
                role="admin",
                is_active=True,
            )
            db.add(admin)

            if initial_settings:
                for key, raw_val in initial_settings.items():
                    if key not in ALLOWED_SETTING_KEYS or raw_val is None:
                        continue
                    str_val = str(raw_val).strip()
                    if key in ("public_url", "repo_url"):
                        str_val = str_val.rstrip("/")
                    existing = (
                        await db.execute(select(InstanceSetting).where(InstanceSetting.key == key))
                    ).scalar_one_or_none()
                    if existing is None:
                        db.add(InstanceSetting(key=key, value=str_val, updated_at=now))
                    else:
                        existing.value = str_val
                        existing.updated_at = now

            await db.commit()
            await db.refresh(admin)
            if initial_settings:
                await load_instance_settings(db)
            return admin
        except IntegrityError:
            await db.rollback()
            return None
        except OperationalError as exc:
            await db.rollback()
            msg = str(exc).lower()
            if "locked" in msg or "busy" in msg:
                if await is_instance_initialized(db):
                    return None
                if attempt < 3:
                    await asyncio.sleep(0.05 * (attempt + 1))
                    continue
            raise

    return None


async def ensure_initial_admin(
    db: AsyncSession,
    settings: Settings,
    *,
    force_default: bool = False,
) -> User | None:
    """Create initial admin when no users exist and an explicit ADMIN_PASSWORD is provided.

    In Zero-.env mode (when ADMIN_PASSWORD is not overridden), leaves users empty
    so the Web Setup Wizard (/setup) handles secure initial admin creation.
    """
    if await is_instance_initialized(db):
        return None
    if not force_default and not settings.has_custom_admin_password:
        logger.info("No users found and no custom ADMIN_PASSWORD set; Web Setup Wizard is active.")
        return None

    admin = await create_initial_admin_atomic(
        db,
        username=settings.admin_username.strip() or "admin",
        password=settings.admin_password,
    )
    if admin is not None:
        logger.info("Bootstrapped initial admin user '%s'.", admin.username)
    return admin
