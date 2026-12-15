from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.bootstrap import has_env_file, instance_config_exists
from app.database import get_db
from app.deps import require_admin
from app.models import AuditLog, Event, Issue, Project, User
from app.schemas import (
    AuditLogItem,
    AuditLogListResponse,
    MaintenanceResponse,
    SanitizerTestRequest,
    SanitizerTestResponse,
    SystemStatusResponse,
)
from app.services.audit import record_audit
from app.services.auth_security import purge_expired_security_records
from app.services.redis_store import get_redis_status
from app.services.retention import purge_expired_events, purge_expired_key_reveals
from app.services.sanitizer import REDACTED, sanitize_value
from app.services.security import resolve_client_ip

router = APIRouter(prefix="/api/v1/system", tags=["system"])


def _sqlite_size_bytes(db_path: Path | None) -> int | None:
    if db_path is None or not db_path.exists():
        return None
    total = db_path.stat().st_size
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            total += sidecar.stat().st_size
    return total


def _build_sqlite_backup_zip(db_path: Path) -> tuple[bytes, str]:
    """Create a consistent WAL-safe SQLite backup archive using sqlite3.backup()."""
    with tempfile.TemporaryDirectory() as tmpdir:
        snapshot_path = Path(tmpdir) / "tracebox.db"
        src = sqlite3.connect(str(db_path))
        dst = sqlite3.connect(str(snapshot_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(snapshot_path, arcname="tracebox.db")
        zip_bytes = buf.getvalue()
        sha = hashlib.sha256(zip_bytes).hexdigest()
        return zip_bytes, sha


@router.get("/status", response_model=SystemStatusResponse)
async def get_system_status(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> SystemStatusResponse:
    settings = get_settings()
    users_count = (await db.execute(select(func.count(User.id)))).scalar_one()
    projects_count = (await db.execute(select(func.count(Project.id)))).scalar_one()
    issues_count = (await db.execute(select(func.count(Issue.id)))).scalar_one()
    events_count = (await db.execute(select(func.count(Event.id)))).scalar_one()
    audit_count = (await db.execute(select(func.count(AuditLog.id)))).scalar_one()

    has_cfg = instance_config_exists()
    return SystemStatusResponse(
        version=settings.app_version,
        app_env=settings.app_env,
        db_dialect=settings.db_dialect_label,
        db_size_bytes=_sqlite_size_bytes(settings.sqlite_file_path()),
        redis_status=get_redis_status(),
        bootstrap_mode="instance_config" if has_cfg else "env",
        env_file_present=has_env_file(),
        users_count=users_count,
        projects_count=projects_count,
        issues_count=issues_count,
        events_count=events_count,
        audit_logs_count=audit_count,
    )


@router.post("/maintenance", response_model=MaintenanceResponse)
async def run_maintenance(
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> MaintenanceResponse:
    settings = get_settings()
    purged_keys = await purge_expired_key_reveals(db)
    purged_sec = await purge_expired_security_records(db)
    purged_ev = await purge_expired_events(db)

    vacuum_ran = False
    if settings.is_sqlite:
        try:
            await db.commit()
            await db.execute(text("VACUUM"))
            vacuum_ran = True
        except Exception:
            vacuum_ran = False

    await record_audit(
        db,
        actor=admin,
        action="SYSTEM_MAINTENANCE",
        entity_type="System",
        details={
            "purged_events": purged_ev,
            "purged_key_reveals": purged_keys,
            "purged_security_records": purged_sec,
            "vacuum_ran": vacuum_ran,
        },
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    return MaintenanceResponse(
        purged_events=purged_ev,
        purged_key_reveals=purged_keys,
        purged_security_records=purged_sec,
        vacuum_ran=vacuum_ran,
    )


@router.get("/backup")
async def download_sqlite_backup(
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> Response:
    settings = get_settings()
    db_path = settings.sqlite_file_path()
    if db_path is None or not db_path.exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="One-click ZIP backup is available for file-based SQLite databases (use pg_dump for PostgreSQL).",
        )

    zip_bytes, sha256 = await asyncio.to_thread(_build_sqlite_backup_zip, db_path)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"tracebox-backup-{ts}.zip"

    await record_audit(
        db,
        actor=admin,
        action="BACKUP_DOWNLOADED",
        entity_type="System",
        entity_id=filename,
        details={"size_bytes": len(zip_bytes), "sha256": sha256},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Backup-SHA256": sha256,
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@router.get("/audit", response_model=AuditLogListResponse)
async def list_audit_logs(
    action: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AuditLogListResponse:
    filters = [AuditLog.action == action.strip()] if action and action.strip() else []
    total = (await db.execute(select(func.count(AuditLog.id)).where(*filters))).scalar_one()
    rows = (
        await db.execute(
            select(AuditLog)
            .where(*filters)
            .order_by(desc(AuditLog.created_at), desc(AuditLog.id))
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()

    items: list[AuditLogItem] = []
    for row in rows:
        parsed = None
        if row.details_json:
            try:
                parsed = json.loads(row.details_json)
            except json.JSONDecodeError:
                parsed = None
        items.append(
            AuditLogItem(
                id=row.id,
                actor_username=row.actor_username,
                action=row.action,
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                details=parsed,
                ip_address=row.ip_address,
                created_at=row.created_at,
            )
        )
    return AuditLogListResponse(items=items, total=total)


@router.post("/test-sanitizer", response_model=SanitizerTestResponse)
async def test_sanitizer(
    body: SanitizerTestRequest,
    _admin: User = Depends(require_admin),
) -> SanitizerTestResponse:
    """Preview Zero-Leak scrubbing against arbitrary raw text or JSON payload."""
    extra_pats: list[str] | None = None
    if body.extra_patterns is not None:
        extra_pats = [line.strip() for line in body.extra_patterns.splitlines() if 3 <= len(line.strip()) <= 120][:25]

    parsed_as_json = False
    try:
        parsed_obj = json.loads(body.sample)
        if isinstance(parsed_obj, (dict, list)):
            sanitized = sanitize_value(parsed_obj, extra_patterns=extra_pats)
            parsed_as_json = True
        else:
            sanitized = sanitize_value(body.sample, extra_patterns=extra_pats)
    except Exception:
        sanitized = sanitize_value(body.sample, extra_patterns=extra_pats)

    serialized = json.dumps(sanitized, ensure_ascii=False) if parsed_as_json else str(sanitized)
    return SanitizerTestResponse(
        sanitized=sanitized,
        parsed_as_json=parsed_as_json,
        redactions_count=serialized.count(REDACTED),
    )
