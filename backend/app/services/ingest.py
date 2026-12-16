from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApiKey, Event, Issue
from app.schemas import IngestEventRequest, IngestEventResponse
from app.services.fingerprint import build_issue_title, compute_fingerprint, derive_culprit
from app.services.notifications import notify_issue_event
from app.services.releases import should_trigger_regression
from app.services.sanitizer import sanitize_string, sanitize_value
from app.services.settings import get_effective_settings
from app.services.webhooks import schedule_webhook_dispatch

logger = logging.getLogger("tracebox.ingest")

SEVERITY_RANK: dict[str, int] = {
    "debug": 0,
    "info": 1,
    "warning": 2,
    "error": 3,
    "fatal": 4,
}


def severity_rank(level: str | None) -> int:
    return SEVERITY_RANK.get(str(level or "error").strip().lower(), 3)


def _to_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _dumps_or_none(data: object | None) -> str | None:
    if data is None:
        return None
    return json.dumps(data, ensure_ascii=False, default=str)


async def _find_existing_event(db: AsyncSession, event_uid: str) -> Event | None:
    return (
        await db.execute(select(Event).where(Event.event_id == event_uid))
    ).scalar_one_or_none()


async def ingest_event(
    db: AsyncSession,
    api_key: ApiKey,
    payload: IngestEventRequest,
) -> IngestEventResponse:
    now = datetime.now(timezone.utc)
    event_ts = _to_utc(payload.timestamp)
    event_uid = payload.event_id.strip() if payload.event_id and payload.event_id.strip() else str(uuid.uuid4())

    # Fast-path idempotency check for retried deliveries with identical event_id
    existing = await _find_existing_event(db, event_uid)
    if existing is not None:
        if existing.project_id == api_key.project_id:
            return IngestEventResponse(
                event_id=existing.event_id,
                issue_id=existing.issue_id,
                status="duplicate",
            )
        # Never allow another project to probe or block an existing event_id
        event_uid = str(uuid.uuid4())

    sanitized_message = sanitize_string(payload.message, max_len=8192)
    sanitized_stack = (
        [sanitize_value(f.model_dump()) for f in payload.stacktrace]
        if payload.stacktrace
        else None
    )
    sanitized_request = sanitize_value(payload.request) if payload.request is not None else None
    sanitized_user = sanitize_value(payload.user) if payload.user is not None else None
    sanitized_tags = sanitize_value(payload.tags) if payload.tags is not None else None
    sanitized_extra = sanitize_value(payload.extra) if payload.extra is not None else None
    sanitized_breadcrumbs = (
        [sanitize_value(b.model_dump(mode="json")) for b in payload.breadcrumbs]
        if payload.breadcrumbs
        else None
    )

    fingerprint = compute_fingerprint(api_key.project_id, payload)
    title = sanitize_string(build_issue_title(payload), max_len=255)
    culprit = derive_culprit(payload)

    issue, trigger_event, severity_escalated = await _upsert_issue(
        db=db,
        project_id=api_key.project_id,
        fingerprint=fingerprint,
        title=title,
        culprit=culprit,
        level=payload.level,
        event_ts=event_ts,
        environment=payload.environment,
        release=payload.release,
    )

    event = Event(
        event_id=event_uid,
        project_id=api_key.project_id,
        issue_id=issue.id,
        timestamp=event_ts,
        environment=payload.environment,
        release=payload.release,
        platform=payload.platform,
        level=payload.level,
        exception_type=payload.exception_type,
        message=sanitized_message,
        stacktrace_json=_dumps_or_none(sanitized_stack),
        request_json=_dumps_or_none(sanitized_request),
        user_json=_dumps_or_none(sanitized_user),
        tags_json=_dumps_or_none(sanitized_tags),
        extra_json=_dumps_or_none(sanitized_extra),
        breadcrumbs_json=_dumps_or_none(sanitized_breadcrumbs),
    )

    try:
        async with db.begin_nested():
            db.add(event)
            await db.flush()
    except IntegrityError:
        # Concurrent duplicate delivery with the exact same event_id
        await db.rollback()
        race_existing = await _find_existing_event(db, event_uid)
        if race_existing is not None and race_existing.project_id == api_key.project_id:
            return IngestEventResponse(
                event_id=race_existing.event_id,
                issue_id=race_existing.issue_id,
                status="duplicate",
            )
        raise

    # Anti-Disk-DoS cap: keep at most max_events_per_issue detailed rows per Issue
    cap = int(get_effective_settings().get("max_events_per_issue", 500))
    stored_count = (
        await db.execute(select(func.count(Event.id)).where(Event.issue_id == issue.id))
    ).scalar_one()
    if stored_count > cap:
        keep_ids_subq = (
            select(Event.id)
            .where(Event.issue_id == issue.id)
            .order_by(desc(Event.timestamp), desc(Event.id))
            .limit(cap)
        )
        await db.execute(
            delete(Event).where(
                Event.issue_id == issue.id,
                Event.id.not_in(keep_ids_subq),
            )
        )

    await db.execute(
        update(ApiKey).where(ApiKey.id == api_key.id).values(last_used_at=now)
    )
    await db.commit()

    # Capture immutable primitives before any post-commit side effects
    issue_id = issue.id
    issue_level = issue.level
    issue_title = issue.title
    issue_culprit = issue.culprit
    issue_events_count = issue.events_count

    if trigger_event or severity_escalated:
        notify_kind = trigger_event or "new_issue"
        try:
            await notify_issue_event(
                db,
                project_id=api_key.project_id,
                issue_id=issue_id,
                event_type=notify_kind,
                level=issue_level,
                issue_title=issue_title,
                environment=payload.environment,
                release=payload.release,
            )
        except Exception:
            logger.exception("Post-ingest notification failed for issue %s", issue_id)

    if trigger_event:
        schedule_webhook_dispatch(
            api_key.project_id,
            trigger_event,
            {
                "event": trigger_event,
                "timestamp": event_ts.isoformat(),
                "project_id": api_key.project_id,
                "issue_id": issue_id,
                "event_id": event_uid,
                "title": issue_title,
                "culprit": issue_culprit,
                "level": issue_level,
                "environment": payload.environment,
                "release": payload.release,
                "events_count": issue_events_count,
            },
        )

    return IngestEventResponse(event_id=event_uid, issue_id=issue_id, status="accepted")


async def _upsert_issue(
    *,
    db: AsyncSession,
    project_id: int,
    fingerprint: str,
    title: str,
    culprit: str | None,
    level: str,
    event_ts: datetime,
    environment: str,
    release: str | None,
) -> tuple[Issue, str | None, bool]:
    stmt = select(Issue).where(
        Issue.project_id == project_id,
        Issue.fingerprint == fingerprint,
    )
    issue = (await db.execute(stmt)).scalar_one_or_none()
    if issue is None:
        candidate = Issue(
            project_id=project_id,
            fingerprint=fingerprint,
            title=title,
            culprit=culprit,
            level=level,
            status="unresolved",
            is_regression=False,
            events_count=1,
            first_seen=event_ts,
            last_seen=event_ts,
            last_environment=environment,
            last_release=release,
        )
        try:
            async with db.begin_nested():
                db.add(candidate)
                await db.flush()
            return candidate, "new_issue", False
        except IntegrityError:
            # Another concurrent worker created the same (project_id, fingerprint) first
            issue = (await db.execute(stmt)).scalar_one()

    trigger_event: str | None = None
    severity_escalated = False
    old_rank = severity_rank(issue.level)
    new_rank = severity_rank(level)

    update_values: dict[str, object] = {
        "events_count": Issue.events_count + 1,
    }
    if event_ts >= _to_utc(issue.last_seen):
        update_values["last_seen"] = event_ts
        update_values["last_environment"] = environment
        if release:
            update_values["last_release"] = release

    if issue.status == "resolved":
        if should_trigger_regression(
            resolved_in_release=issue.resolved_in_release,
            incoming_release=release,
        ):
            update_values["status"] = "unresolved"
            update_values["is_regression"] = True
            update_values["resolved_in_release"] = None
            # Fresh lifecycle on regression starts at the regression event's actual severity
            update_values["level"] = level
            trigger_event = "regression"
    else:
        # Active/ignored Issue: escalate upward on higher severity, never auto-downgrade
        if new_rank > old_rank:
            update_values["level"] = level
            if issue.status == "unresolved" and old_rank < SEVERITY_RANK["error"] <= new_rank:
                severity_escalated = True

    await db.execute(
        update(Issue).where(Issue.id == issue.id).values(**update_values)
    )
    await db.flush()
    await db.refresh(issue)
    return issue, trigger_event, severity_escalated
