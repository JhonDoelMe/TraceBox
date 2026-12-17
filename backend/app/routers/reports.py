from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import ensure_project_access, get_current_user
from app.models import User
from app.services.reports import build_report_data, render_report_pdf
from app.services.settings import load_instance_settings

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


def _parse_iso_date(raw: str | None, *, end_of_day: bool = False) -> datetime | None:
    if not raw or not raw.strip():
        return None
    val = raw.strip()
    try:
        if len(val) == 10:
            dt = datetime.strptime(val, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if end_of_day:
                dt = dt.replace(hour=23, minute=59, second=59)
            return dt
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid date format: {val} (expected YYYY-MM-DD)",
        ) from exc


@router.get("/summary")
async def get_report_summary(
    project_id: int | None = Query(default=None),
    days: int = Query(default=7, ge=1, le=365),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    environment: str | None = Query(default=None),
    status_filter: str | None = Query(default="all", alias="status"),
    level: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    if project_id is not None:
        await ensure_project_access(db, user, project_id)
    dt_from = _parse_iso_date(date_from, end_of_day=False)
    dt_to = _parse_iso_date(date_to, end_of_day=True)
    return await build_report_data(
        db,
        project_id=project_id,
        days=days,
        date_from=dt_from,
        date_to=dt_to,
        environment=environment or None,
        status_filter=status_filter or "all",
        level=level or None,
    )


@router.get("/export-pdf")
async def export_report_pdf(
    project_id: int | None = Query(default=None),
    days: int = Query(default=7, ge=1, le=365),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    environment: str | None = Query(default=None),
    status_filter: str | None = Query(default="all", alias="status"),
    level: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    if project_id is not None:
        await ensure_project_access(db, user, project_id)
    await load_instance_settings(db)
    dt_from = _parse_iso_date(date_from, end_of_day=False)
    dt_to = _parse_iso_date(date_to, end_of_day=True)
    data = await build_report_data(
        db,
        project_id=project_id,
        days=days,
        date_from=dt_from,
        date_to=dt_to,
        environment=environment or None,
        status_filter=status_filter or "all",
        level=level or None,
    )
    pdf_bytes, sha = await asyncio.to_thread(render_report_pdf, data, generated_by=user.username)
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    filename = f"tracebox-report-{date_tag}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Report-SHA256": sha,
            "Cache-Control": "no-store",
        },
    )
