from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import ApiKey, Event, Issue, Notification, Project
from app.services.bootstrap import ensure_initial_admin
from app.services.notifications import reset_notification_cooldown


async def test_severity_aggregation_escalates_never_downgrades_and_notifies(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    reset_notification_cooldown()
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    auth_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    project, api_key, raw_key = project_with_key
    api_key.rate_limit_rpm = 100
    await db_session.commit()

    base_payload = {
        "exception_type": "UpstreamTimeout",
        "message": "External API failed",
        "fingerprint": ["upstream-timeout-test"],
        "environment": "production",
    }

    # 1. First event is WARNING -> Issue starts as warning; default notify_min_level=error so 0 notifications
    r1 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={**base_payload, "event_id": str(uuid.uuid4()), "level": "warning"},
    )
    assert r1.status_code == 202
    issue_id = r1.json()["issue_id"]

    detail1 = (await client.get(f"/api/v1/issues/{issue_id}", headers=auth_headers)).json()
    assert detail1["issue"]["level"] == "warning"
    assert detail1["latest_event"]["level"] == "warning"
    notifs1 = (await db_session.execute(select(func.count(Notification.id)))).scalar_one()
    assert notifs1 == 0

    # 2. Second event is ERROR -> Issue MUST escalate from warning -> error and trigger notification!
    r2 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={**base_payload, "event_id": str(uuid.uuid4()), "level": "error"},
    )
    assert r2.status_code == 202
    assert r2.json()["issue_id"] == issue_id

    detail2 = (await client.get(f"/api/v1/issues/{issue_id}", headers=auth_headers)).json()
    assert detail2["issue"]["level"] == "error"
    assert detail2["latest_event"]["level"] == "error"
    # List filter by level=error must now include this Issue
    list_err = (await client.get(f"/api/v1/issues?project_id={project.id}&level=error", headers=auth_headers)).json()
    assert any(it["id"] == issue_id for it in list_err["items"])
    notifs2 = (await db_session.execute(select(func.count(Notification.id)))).scalar_one()
    assert notifs2 == 1

    # 3. Third event is WARNING -> Issue MUST NOT downgrade (stays error), Event preserves its own level=warning
    ev3_id = str(uuid.uuid4())
    r3 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={**base_payload, "event_id": ev3_id, "level": "warning"},
    )
    assert r3.status_code == 202
    detail3 = (await client.get(f"/api/v1/issues/{issue_id}", headers=auth_headers)).json()
    assert detail3["issue"]["level"] == "error"
    ev3 = (await db_session.execute(select(Event).where(Event.event_id == ev3_id))).scalar_one()
    assert ev3.level == "warning"

    # 4. Fourth event is FATAL -> escalates error -> fatal
    r4 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={**base_payload, "event_id": str(uuid.uuid4()), "level": "fatal"},
    )
    assert r4.status_code == 202
    detail4 = (await client.get(f"/api/v1/issues/{issue_id}", headers=auth_headers)).json()
    assert detail4["issue"]["level"] == "fatal"
    assert detail4["issue"]["events_count"] == 4

    # 5. Retrying the exact same event_id does NOT create duplicate notifications or increment count
    reset_notification_cooldown()
    r4_dup = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={**base_payload, "event_id": r4.json()["event_id"], "level": "fatal"},
    )
    assert r4_dup.status_code == 202
    assert r4_dup.json()["status"] == "duplicate"
    issue_after_dup = (await db_session.execute(select(Issue).where(Issue.id == issue_id))).scalar_one()
    assert issue_after_dup.events_count == 4


async def test_severity_lifecycle_on_resolved_regression(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    reset_notification_cooldown()
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    auth_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    _project, api_key, raw_key = project_with_key
    api_key.rate_limit_rpm = 100
    await db_session.commit()

    fp = ["regression-severity-test"]
    r1 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"exception_type": "CrashError", "message": "boom", "level": "fatal", "release": "1.0.0", "fingerprint": fp},
    )
    issue_id = r1.json()["issue_id"]

    # Resolve in release 1.0.1
    await client.patch(
        f"/api/v1/issues/{issue_id}",
        headers=auth_headers,
        json={"status": "resolved", "resolved_in_release": "1.0.1"},
    )

    # Stale event from 1.0.0 with warning -> does NOT reopen and does NOT downgrade fatal
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"exception_type": "CrashError", "message": "boom", "level": "warning", "release": "1.0.0", "fingerprint": fp},
    )
    issue = (await db_session.execute(select(Issue).where(Issue.id == issue_id))).scalar_one()
    assert issue.status == "resolved"
    assert issue.level == "fatal"

    # Real regression in 1.0.2 with error -> reopens as regression with fresh severity=error
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"exception_type": "CrashError", "message": "boom", "level": "error", "release": "1.0.2", "fingerprint": fp},
    )
    await db_session.refresh(issue)
    assert issue.status == "unresolved"
    assert issue.is_regression is True
    assert issue.level == "error"
