from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApiKey, Event, Project
from app.services.auth_security import purge_expired_security_records

logger = logging.getLogger("tracebox.retention")


async def purge_expired_key_reveals(db: AsyncSession) -> int:
    """Erase encrypted API key previews whose 48-hour reveal window has elapsed."""
    now = datetime.now(timezone.utc)
    res = await db.execute(
        update(ApiKey)
        .where(
            ApiKey.encrypted_key.is_not(None),
            ApiKey.reveal_until.is_not(None),
            ApiKey.reveal_until < now,
        )
        .values(encrypted_key=None, reveal_until=None)
    )
    cleared = res.rowcount or 0
    if cleared > 0:
        await db.commit()
        logger.info("Purged %d expired encrypted API key previews.", cleared)
    return cleared


async def purge_expired_events(db: AsyncSession) -> int:
    """Delete events older than each project's retention_days and scrub expired security data."""
    await purge_expired_key_reveals(db)
    await purge_expired_security_records(db)

    now = datetime.now(timezone.utc)
    projects = (await db.execute(select(Project))).scalars().all()
    total_deleted = 0

    for project in projects:
        retention = max(1, project.retention_days)
        cutoff = now - timedelta(days=retention)
        res = await db.execute(
            delete(Event).where(
                Event.project_id == project.id,
                Event.timestamp < cutoff,
            )
        )
        total_deleted += res.rowcount or 0

    if total_deleted > 0:
        await db.commit()
        logger.info("Retention cleanup purged %d expired events.", total_deleted)
    return total_deleted
