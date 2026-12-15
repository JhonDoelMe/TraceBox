from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, User
from app.services.sanitizer import sanitize_value


async def record_audit(
    db: AsyncSession,
    *,
    actor: User | None,
    action: str,
    entity_type: str,
    entity_id: str | int | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
    commit: bool = True,
) -> AuditLog:
    sanitized = sanitize_value(details) if details else None
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        actor_username=actor.username if actor else "system",
        action=action[:64],
        entity_type=entity_type[:64],
        entity_id=str(entity_id)[:64] if entity_id is not None else None,
        details_json=json.dumps(sanitized, ensure_ascii=False, default=str) if sanitized else None,
        ip_address=ip_address[:64] if ip_address else None,
    )
    db.add(entry)
    if commit:
        await db.commit()
    return entry
