from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user, require_admin
from app.models import Event, Issue, Project, User
from app.schemas import (
    EventDetail,
    EventListItem,
    EventListResponse,
    IssueDetailResponse,
    IssueListItem,
    IssueListResponse,
    IssueStatusUpdateRequest,
    SparklineBucket,
)

router = APIRouter(prefix="/api/v1/issues", tags=["issues"])


def _loads_or_none(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _event_to_detail(ev: Event) -> EventDetail:
    return EventDetail(
        id=ev.id,
        event_id=ev.event_id,
        project_id=ev.project_id,
        issue_id=ev.issue_id,
        timestamp=ev.timestamp,
        environment=ev.environment,
        release=ev.release,
        platform=ev.platform,
        level=ev.level,
        exception_type=ev.exception_type,
        message=ev.message,
        stacktrace=_loads_or_none(ev.stacktrace_json),
        request=_loads_or_none(ev.request_json),
        user=_loads_or_none(ev.user_json),
        tags=_loads_or_none(ev.tags_json),
        extra=_loads_or_none(ev.extra_json),
        breadcrumbs=_loads_or_none(ev.breadcrumbs_json),
    )


def _issue_to_item(issue: Issue, project: Project) -> IssueListItem:
    item = IssueListItem.model_validate(issue)
    item.project_slug = project.slug
    item.project_name = project.name
    return item


def _build_24h_sparkline(timestamps: list[datetime]) -> list[SparklineBucket]:
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    buckets: dict[datetime, int] = {}
    ordered_hours: list[datetime] = []
    for offset in range(23, -1, -1):
        hr = now - timedelta(hours=offset)
        buckets[hr] = 0
        ordered_hours.append(hr)

    for ts in timestamps:
        utc_ts = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
        hr = utc_ts.replace(minute=0, second=0, microsecond=0)
        if hr in buckets:
            buckets[hr] += 1

    return [
        SparklineBucket(hour=hr.strftime("%H:00"), count=buckets[hr])
        for hr in ordered_hours
    ]


@router.get("", response_model=IssueListResponse)
async def list_issues(
    project_id: int | None = Query(default=None),
    issue_status: str = Query(default="unresolved", alias="status"),
    environment: str | None = Query(default=None),
    level: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    sort: str = Query(default="last_seen"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueListResponse:
    filters = []
    if project_id is not None:
        filters.append(Issue.project_id == project_id)
    if issue_status and issue_status != "all":
        filters.append(Issue.status == issue_status)
    if environment:
        filters.append(Issue.last_environment == environment.strip().lower())
    if level:
        filters.append(Issue.level == level.strip().lower())
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        filters.append(or_(Issue.title.ilike(pattern), Issue.culprit.ilike(pattern)))

    total_stmt = select(func.count(Issue.id)).where(*filters)
    total = (await db.execute(total_stmt)).scalar_one()

    if sort == "events_count":
        order_col = desc(Issue.events_count)
    elif sort == "first_seen":
        order_col = desc(Issue.first_seen)
    else:
        order_col = desc(Issue.last_seen)

    stmt = (
        select(Issue, Project)
        .join(Project, Project.id == Issue.project_id)
        .where(*filters)
        .order_by(order_col, desc(Issue.id))
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = (await db.execute(stmt)).all()
    items = [_issue_to_item(issue, proj) for issue, proj in rows]
    return IssueListResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/{issue_id}", response_model=IssueDetailResponse)
async def get_issue_detail(
    issue_id: int,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueDetailResponse:
    row = (
        await db.execute(
            select(Issue, Project)
            .join(Project, Project.id == Issue.project_id)
            .where(Issue.id == issue_id)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    issue, project = row

    latest_ev = (
        await db.execute(
            select(Event)
            .where(Event.issue_id == issue.id)
            .order_by(desc(Event.timestamp), desc(Event.id))
            .limit(1)
        )
    ).scalar_one_or_none()

    total_stored = (
        await db.execute(select(func.count(Event.id)).where(Event.issue_id == issue.id))
    ).scalar_one()

    cutoff_24h = datetime.now(timezone.utc) - timedelta(hours=24)
    recent_timestamps = (
        await db.execute(
            select(Event.timestamp).where(
                Event.issue_id == issue.id,
                Event.timestamp >= cutoff_24h,
            )
        )
    ).scalars().all()

    return IssueDetailResponse(
        issue=_issue_to_item(issue, project),
        sparkline_24h=_build_24h_sparkline(list(recent_timestamps)),
        latest_event=_event_to_detail(latest_ev) if latest_ev else None,
        total_stored_events=total_stored,
    )


@router.get("/{issue_id}/events", response_model=EventListResponse)
async def list_issue_events(
    issue_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EventListResponse:
    exists = (await db.execute(select(Issue.id).where(Issue.id == issue_id))).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")

    total = (
        await db.execute(select(func.count(Event.id)).where(Event.issue_id == issue_id))
    ).scalar_one()
    events = (
        await db.execute(
            select(Event)
            .where(Event.issue_id == issue_id)
            .order_by(desc(Event.timestamp), desc(Event.id))
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()
    items = [
        EventListItem(
            id=ev.id,
            event_id=ev.event_id,
            timestamp=ev.timestamp,
            environment=ev.environment,
            release=ev.release,
            level=ev.level,
            message=ev.message[:200],
        )
        for ev in events
    ]
    return EventListResponse(items=items, total=total)


@router.get("/{issue_id}/events/{event_id}", response_model=EventDetail)
async def get_issue_event(
    issue_id: int,
    event_id: str,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EventDetail:
    ev = (
        await db.execute(
            select(Event).where(Event.issue_id == issue_id, Event.event_id == event_id)
        )
    ).scalar_one_or_none()
    if ev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return _event_to_detail(ev)


@router.patch("/{issue_id}", response_model=IssueListItem)
async def update_issue_status(
    issue_id: int,
    body: IssueStatusUpdateRequest,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueListItem:
    row = (
        await db.execute(
            select(Issue, Project)
            .join(Project, Project.id == Issue.project_id)
            .where(Issue.id == issue_id)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    issue, project = row
    issue.status = body.status
    if body.status in ("resolved", "ignored"):
        issue.is_regression = False
    await db.commit()
    await db.refresh(issue)
    return _issue_to_item(issue, project)


@router.delete("/{issue_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_issue(
    issue_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> None:
    issue = (await db.execute(select(Issue).where(Issue.id == issue_id))).scalar_one_or_none()
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    await db.delete(issue)
    await db.commit()
