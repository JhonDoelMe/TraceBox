from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import User
from app.services.security import hash_password

logger = logging.getLogger("tracebox.bootstrap")


async def ensure_initial_admin(db: AsyncSession, settings: Settings) -> User | None:
    """Create the initial admin account on first startup when no users exist."""
    count = (await db.execute(select(func.count(User.id)))).scalar_one()
    if count > 0:
        return None
    admin = User(
        username=settings.admin_username.strip(),
        password_hash=hash_password(settings.admin_password),
        role="admin",
        is_active=True,
    )
    db.add(admin)
    await db.commit()
    logger.info("Bootstrapped initial admin user '%s'.", admin.username)
    return admin
