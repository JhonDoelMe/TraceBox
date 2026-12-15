from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import ApiKey, Event, Issue, Project
from app.services.bootstrap import ensure_initial_admin
from app.services.retention import purge_expired_events
from app.services.sanitizer import REDACTED
from app.services.security import generate_api_key, verify_password


async def test_health_endpoints(client: httpx.AsyncClient) -> None:
    live = await client.get("/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"

    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"


async def test_bootstrap_initial_admin(db_session: AsyncSession, test_settings: Settings) -> None:
    admin = await ensure_initial_admin(db_session, test_settings)
    assert admin is not None
    assert admin.username == test_settings.admin_username
    assert admin.role == "admin"
    assert verify_password(test_settings.admin_password, admin.password_hash)

    # Second call is a no-op
    second = await ensure_initial_admin(db_session, test_settings)
    assert second is None


def test_production_safety_blocks_default_secrets() -> None:
    prod_bad = Settings(app_env="production")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        prod_bad.validate_production_safety()

    prod_short_pass = Settings(app_env="production", secret_key="x" * 40, admin_password="short")
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        prod_short_pass.validate_production_safety()

    # Zero-.env mode (default placeholder admin_password -> Web Setup Wizard active) is valid with strong SECRET_KEY
    prod_wizard_ok = Settings(app_env="production", secret_key="s" * 40)
    prod_wizard_ok.validate_production_safety()

    prod_ok = Settings(
        app_env="production",
        secret_key="s" * 40,
        admin_password="StrongAdminPassword!123",
    )
    prod_ok.validate_production_safety()


async def test_ingest_rejects_missing_and_invalid_keys(client: httpx.AsyncClient) -> None:
    r1 = await client.post("/api/v1/ingest", json={"message": "boom"})
    assert r1.status_code == 401

    r2 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": "tbx_invalid_key"},
        json={"message": "boom"},
    )
    assert r2.status_code == 401


async def test_ingest_groups_events_and_sanitizes_secrets(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    _project, _key, raw_key = project_with_key
    body = {
        "level": "error",
        "environment": "production",
        "release": "6.6.4",
        "platform": "python",
        "exception_type": "ValueError",
        "message": "Invalid fuel reading: 1234",
        "stacktrace": [
            {"filename": "app/fuel.py", "function": "refuel", "lineno": 88, "in_app": True}
        ],
        "request": {
            "url": "https://app.example.com/api/v1/orders",
            "headers": {"Authorization": "Bearer secret-token", "Accept": "application/json"},
        },
        "extra": {"password": "top-secret-password", "liters": 50},
    }

    r1 = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key}, json=body)
    assert r1.status_code == 202
    data1 = r1.json()

    body2 = {**body, "message": "Invalid fuel reading: 9999"}
    r2 = await client.post(
        "/api/v1/ingest",
        headers={"Authorization": f"Bearer {raw_key}"},
        json=body2,
    )
    assert r2.status_code == 202
    data2 = r2.json()

    # Same issue, two distinct events
    assert data1["issue_id"] == data2["issue_id"]
    assert data1["event_id"] != data2["event_id"]

    issue = (await db_session.execute(select(Issue).where(Issue.id == data1["issue_id"]))).scalar_one()
    assert issue.events_count == 2
    assert issue.status == "unresolved"
    assert issue.is_regression is False
    assert issue.culprit == "app/fuel.py:refuel"

    ev = (await db_session.execute(select(Event).where(Event.event_id == data1["event_id"]))).scalar_one()
    req_json = json.loads(ev.request_json or "{}")
    extra_json = json.loads(ev.extra_json or "{}")
    assert req_json["headers"]["Authorization"] == REDACTED
    assert extra_json["password"] == REDACTED
    assert extra_json["liters"] == 50


async def test_ingest_triggers_auto_regression_on_resolved_issue(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    _project, _key, raw_key = project_with_key
    payload = {"exception_type": "KeyError", "message": "missing key 'tank'"}

    r1 = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key}, json=payload)
    issue_id = r1.json()["issue_id"]

    issue = (await db_session.execute(select(Issue).where(Issue.id == issue_id))).scalar_one()
    issue.status = "resolved"
    await db_session.commit()

    r2 = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key}, json=payload)
    assert r2.status_code == 202

    await db_session.refresh(issue)
    assert issue.status == "unresolved"
    assert issue.is_regression is True
    assert issue.events_count == 2


async def test_ingest_enforces_allowed_origins_for_browser_key(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    project, _key, _raw = project_with_key
    raw_browser_key, prefix, key_hash = generate_api_key()
    browser_key = ApiKey(
        project_id=project.id,
        label="browser",
        key_prefix=prefix,
        key_hash=key_hash,
        key_type="browser",
        allowed_origins="https://app.example.com, https://staging.example.com",
        rate_limit_rpm=60,
        is_active=True,
    )
    db_session.add(browser_key)
    await db_session.commit()

    bad = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_browser_key, "Origin": "https://evil.example.com"},
        json={"message": "js error"},
    )
    assert bad.status_code == 403

    good = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_browser_key, "Origin": "https://app.example.com"},
        json={"message": "js error"},
    )
    assert good.status_code == 202
    assert good.headers["access-control-allow-origin"] == "https://app.example.com"


async def test_ingest_rate_limit_and_payload_size(
    client: httpx.AsyncClient,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    _project, api_key, raw_key = project_with_key

    # Oversized payload (> 65536 bytes in test_settings)
    huge = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key, "Content-Type": "application/json"},
        content=b'{"message": "' + (b"x" * 70_000) + b'"}',
    )
    assert huge.status_code == 413

    # Rate limit (fixture sets rate_limit_rpm=10; 1 request was already counted before size check)
    status_codes = []
    for i in range(api_key.rate_limit_rpm + 2):
        resp = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": raw_key},
            json={"message": f"burst {i}"},
        )
        status_codes.append(resp.status_code)
    assert 429 in status_codes


async def test_retention_purges_only_expired_events(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    _project, _key, raw_key = project_with_key
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    new_ts = datetime.now(timezone.utc).isoformat()

    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"message": "old error", "timestamp": old_ts},
    )
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"message": "fresh error", "timestamp": new_ts},
    )

    deleted = await purge_expired_events(db_session)
    assert deleted == 1

    remaining = (await db_session.execute(select(Event))).scalars().all()
    assert len(remaining) == 1
    assert remaining[0].message == "fresh error"
