from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import ensure_project_access, get_accessible_project_ids, get_current_user
from app.models import Issue, Project, User
from app.schemas import IssueAiReportResponse
from app.services.ai_report import build_bulk_ai_report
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


@router.get("/ai-markdown", response_model=IssueAiReportResponse)
async def export_report_ai_markdown(
    project_id: int | None = Query(default=None),
    days: int = Query(default=7, ge=1, le=365),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    environment: str | None = Query(default=None),
    status_filter: str | None = Query(default="unresolved", alias="status"),
    level: str | None = Query(default=None),
    group_similar: bool = Query(default=True),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueAiReportResponse:
    if project_id is not None:
        await ensure_project_access(db, user, project_id)
    allowed = await get_accessible_project_ids(db, user)
    dt_from = _parse_iso_date(date_from, end_of_day=False)
    dt_to = _parse_iso_date(date_to, end_of_day=True)
    now_utc = datetime.now(timezone.utc)
    if dt_from is None:
        dt_from = now_utc - timedelta(days=days)
    if dt_to is None:
        dt_to = now_utc

    stmt = select(Issue).where(
        Issue.last_seen >= dt_from.replace(tzinfo=None),
        Issue.last_seen <= dt_to.replace(tzinfo=None),
    )
    if project_id is not None:
        stmt = stmt.where(Issue.project_id == project_id)
    elif allowed is not None:
        if not allowed:
            return IssueAiReportResponse(**(await build_bulk_ai_report(db, [], {})))
        stmt = stmt.where(Issue.project_id.in_(allowed))
    if environment:
        stmt = stmt.where(Issue.last_environment == environment)
    if level:
        stmt = stmt.where(Issue.level == level)
    if status_filter == "regressions":
        stmt = stmt.where(Issue.is_regression.is_(True))
    elif status_filter and status_filter != "all":
        stmt = stmt.where(Issue.status == status_filter)

    issues = (await db.execute(stmt.order_by(Issue.last_seen.desc()).limit(100))).scalars().all()
    proj_ids = list({i.project_id for i in issues})
    projects_by_id: dict[int, Project] = {}
    if proj_ids:
        proj_rows = (await db.execute(select(Project).where(Project.id.in_(proj_ids)))).scalars().all()
        projects_by_id = {p.id: p for p in proj_rows}
    period_label = f"{dt_from.strftime('%d.%m.%Y')} — {dt_to.strftime('%d.%m.%Y')}"
    report = await build_bulk_ai_report(
        db,
        list(issues),
        projects_by_id,
        group_similar=group_similar,
        period_label=period_label,
    )
    return IssueAiReportResponse(**report)
