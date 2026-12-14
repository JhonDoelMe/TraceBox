from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event, Project

logger = logging.getLogger("tracebox.retention")


async def purge_expired_events(db: AsyncSession) -> int:
    """Delete events older than each project's retention_days. Returns deleted row count."""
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
