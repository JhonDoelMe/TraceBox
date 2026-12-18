from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import (
    ensure_issue_write,
    ensure_project_access,
    ensure_project_manage,
    get_accessible_project_ids,
    get_current_user,
)
from app.models import Event, Issue, IssueNote, Project, User
from app.schemas import (
    EventDetail,
    EventListItem,
    EventListResponse,
    IssueAiReportRequest,
    IssueAiReportResponse,
    IssueBulkActionRequest,
    IssueBulkActionResponse,
    IssueDetailResponse,
    IssueListItem,
    IssueListResponse,
    IssueNoteCreateRequest,
    IssueNoteResponse,
    IssuesStatsResponse,
    IssueStatusUpdateRequest,
    SparklineBucket,
)
from app.services.ai_report import build_bulk_ai_report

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


@router.get("/stats", response_model=IssuesStatsResponse)
async def get_issues_stats(
    project_id: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssuesStatsResponse:
    allowed = await get_accessible_project_ids(db, user)
    if project_id is not None and allowed is not None and project_id not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access to this project is restricted")
    if allowed is not None and not allowed:
        return IssuesStatsResponse(
            unresolved_count=0,
            events_24h=0,
            regressions_count=0,
            active_projects_count=0,
            total_issues_count=0,
        )

    issue_filters = []
    event_filters = []
    if project_id is not None:
        issue_filters.append(Issue.project_id == project_id)
        event_filters.append(Event.project_id == project_id)
    elif allowed is not None:
        issue_filters.append(Issue.project_id.in_(allowed))
        event_filters.append(Event.project_id.in_(allowed))

    unresolved_count = (
        await db.execute(
            select(func.count(Issue.id)).where(Issue.status == "unresolved", *issue_filters)
        )
    ).scalar_one()
    regressions_count = (
        await db.execute(
            select(func.count(Issue.id)).where(
                Issue.status == "unresolved",
                Issue.is_regression.is_(True),
                *issue_filters,
            )
        )
    ).scalar_one()
    total_issues_count = (
        await db.execute(select(func.count(Issue.id)).where(*issue_filters))
    ).scalar_one()

    cutoff_24h = datetime.now(timezone.utc) - timedelta(hours=24)
    events_24h = (
        await db.execute(
            select(func.count(Event.id)).where(Event.timestamp >= cutoff_24h, *event_filters)
        )
    ).scalar_one()

    proj_stmt = select(func.count(Project.id))
    if allowed is not None:
        proj_stmt = proj_stmt.where(Project.id.in_(allowed))
    active_projects_count = (await db.execute(proj_stmt)).scalar_one()

    return IssuesStatsResponse(
        unresolved_count=unresolved_count,
        events_24h=events_24h,
        regressions_count=regressions_count,
        active_projects_count=active_projects_count,
        total_issues_count=total_issues_count,
    )


@router.post("/bulk", response_model=IssueBulkActionResponse)
async def bulk_update_issues(
    body: IssueBulkActionRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueBulkActionResponse:
    ids = list(dict.fromkeys(body.issue_ids))
    # Verify per-issue project permissions
    issue_projects = (
        await db.execute(select(Issue.id, Issue.project_id).where(Issue.id.in_(ids)))
    ).all()
    project_ids_in_batch = {pid for _, pid in issue_projects}
    if body.action == "delete":
        for pid in project_ids_in_batch:
            await ensure_project_manage(db, user, pid)
        if not issue_projects and user.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Project owner or admin privileges required",
            )
        res = await db.execute(delete(Issue).where(Issue.id.in_([iid for iid, _ in issue_projects])))
        await db.commit()
        return IssueBulkActionResponse(affected=res.rowcount or 0, action=body.action)

    for pid in project_ids_in_batch:
        await ensure_issue_write(db, user, pid)
    allowed = await get_accessible_project_ids(db, user)
    if allowed is not None and not allowed:
        if user.role == "user":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Member, project owner, or admin privileges required",
            )
        return IssueBulkActionResponse(affected=0, action=body.action)

    status_map = {
        "resolve": ("resolved", False),
        "ignore": ("ignored", False),
        "reopen": ("unresolved", None),
    }
    new_status, new_reg = status_map[body.action]
    values: dict[str, Any] = {"status": new_status}
    if new_reg is not None:
        values["is_regression"] = new_reg
    stmt = update(Issue).where(Issue.id.in_(ids))
    if allowed is not None:
        stmt = stmt.where(Issue.project_id.in_(allowed))
    res = await db.execute(stmt.values(**values))
    await db.commit()
    return IssueBulkActionResponse(affected=res.rowcount or 0, action=body.action)


@router.post("/ai-report", response_model=IssueAiReportResponse)
async def generate_bulk_ai_report(
    body: IssueAiReportRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueAiReportResponse:
    ids = list(dict.fromkeys(body.issue_ids))
    allowed = await get_accessible_project_ids(db, user)
    stmt = select(Issue).where(Issue.id.in_(ids)).order_by(Issue.last_seen.desc())
    if allowed is not None:
        if not allowed:
            return IssueAiReportResponse(**(await build_bulk_ai_report(db, [], {})))
        stmt = stmt.where(Issue.project_id.in_(allowed))
    issues = (await db.execute(stmt)).scalars().all()
    proj_ids = list({i.project_id for i in issues})
    projects_by_id: dict[int, Project] = {}
    if proj_ids:
        proj_rows = (await db.execute(select(Project).where(Project.id.in_(proj_ids)))).scalars().all()
        projects_by_id = {p.id: p for p in proj_rows}
    report = await build_bulk_ai_report(
        db,
        list(issues),
        projects_by_id,
        group_similar=body.group_similar,
        include_breadcrumbs=body.include_breadcrumbs,
        include_notes=body.include_notes,
    )
    return IssueAiReportResponse(**report)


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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueListResponse:
    allowed = await get_accessible_project_ids(db, user)
    if project_id is not None and allowed is not None and project_id not in allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access to this project is restricted")
    if allowed is not None and not allowed:
        return IssueListResponse(items=[], total=0, page=page, page_size=page_size)

    filters = []
    if project_id is not None:
        filters.append(Issue.project_id == project_id)
    elif allowed is not None:
        filters.append(Issue.project_id.in_(allowed))
    if issue_status and issue_status != "all":
        filters.append(Issue.status == issue_status)
    if environment:
        filters.append(Issue.last_environment == environment.strip().lower())
    if level:
        filters.append(Issue.level == level.strip().lower())
    if q and q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        filters.append(
            or_(
                Issue.title.ilike(pattern, escape="\\"),
                Issue.culprit.ilike(pattern, escape="\\"),
            )
        )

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
    user: User = Depends(get_current_user),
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
    await ensure_project_access(db, user, row[0].project_id)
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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EventListResponse:
    proj_id = (await db.execute(select(Issue.project_id).where(Issue.id == issue_id))).scalar_one_or_none()
    if proj_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    await ensure_project_access(db, user, proj_id)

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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EventDetail:
    ev = (
        await db.execute(
            select(Event).where(Event.issue_id == issue_id, Event.event_id == event_id)
        )
    ).scalar_one_or_none()
    if ev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    await ensure_project_access(db, user, ev.project_id)
    return _event_to_detail(ev)


@router.get("/{issue_id}/notes", response_model=list[IssueNoteResponse])
async def list_issue_notes(
    issue_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[IssueNoteResponse]:
    proj_id = (await db.execute(select(Issue.project_id).where(Issue.id == issue_id))).scalar_one_or_none()
    if proj_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    await ensure_project_access(db, user, proj_id)
    notes = (
        await db.execute(
            select(IssueNote)
            .where(IssueNote.issue_id == issue_id)
            .order_by(IssueNote.created_at.asc(), IssueNote.id.asc())
        )
    ).scalars().all()
    return [IssueNoteResponse.model_validate(n) for n in notes]


@router.post(
    "/{issue_id}/notes",
    response_model=IssueNoteResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_issue_note(
    issue_id: int,
    body: IssueNoteCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IssueNoteResponse:
    proj_id = (await db.execute(select(Issue.project_id).where(Issue.id == issue_id))).scalar_one_or_none()
    if proj_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    await ensure_project_access(db, user, proj_id)
    text = body.body.strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Note cannot be empty")
    note = IssueNote(
        issue_id=issue_id,
        author_id=user.id,
        author_username=user.username,
        body=text,
    )
    db.add(note)
    await db.commit()
    await db.refresh(note)
    return IssueNoteResponse.model_validate(note)


@router.delete("/{issue_id}/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_issue_note(
    issue_id: int,
    note_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    proj_id = (await db.execute(select(Issue.project_id).where(Issue.id == issue_id))).scalar_one_or_none()
    if proj_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    await ensure_project_access(db, user, proj_id)
    note = (
        await db.execute(
            select(IssueNote).where(IssueNote.id == note_id, IssueNote.issue_id == issue_id)
        )
    ).scalar_one_or_none()
    if note is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    if user.role != "admin" and note.author_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot delete another user's note")
    await db.delete(note)
    await db.commit()


@router.patch("/{issue_id}", response_model=IssueListItem)
async def update_issue_status(
    issue_id: int,
    body: IssueStatusUpdateRequest,
    user: User = Depends(get_current_user),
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
    await ensure_issue_write(db, user, issue.project_id)
    issue.status = body.status
    if body.status == "resolved":
        issue.is_regression = False
        issue.resolved_in_release = (
            body.resolved_in_release.strip()[:64]
            if body.resolved_in_release and body.resolved_in_release.strip()
            else None
        )
    elif body.status == "ignored":
        issue.is_regression = False
    elif body.status == "unresolved":
        issue.resolved_in_release = None
    await db.commit()
    await db.refresh(issue)
    return _issue_to_item(issue, project)


@router.delete("/{issue_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_issue(
    issue_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    issue = (await db.execute(select(Issue).where(Issue.id == issue_id))).scalar_one_or_none()
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    await ensure_project_manage(db, user, issue.project_id)
    await db.delete(issue)
    await db.commit()
