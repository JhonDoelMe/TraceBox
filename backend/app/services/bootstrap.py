from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import User
from app.services.security import hash_password

logger = logging.getLogger("tracebox.bootstrap")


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
    count = (await db.execute(select(func.count(User.id)))).scalar_one()
    if count > 0:
        return None
    if not force_default and not settings.has_custom_admin_password:
        logger.info("No users found and no custom ADMIN_PASSWORD set; Web Setup Wizard is active.")
        return None
    admin = User(
        username=settings.admin_username.strip() or "admin",
        password_hash=hash_password(settings.admin_password),
        role="admin",
        is_active=True,
    )
    db.add(admin)
    await db.commit()
    logger.info("Bootstrapped initial admin user '%s'.", admin.username)
    return admin
