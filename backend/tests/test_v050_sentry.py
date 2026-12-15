from __future__ import annotations

import gzip
import json
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApiKey, Event, Issue, Project
from app.services.sanitizer import REDACTED


def _build_envelope(event_dict: dict, extra_items: list[tuple[dict, bytes]] | None = None) -> bytes:
    ev_id = event_dict.get("event_id") or uuid.uuid4().hex
    header = json.dumps({"event_id": ev_id, "sdk": {"name": "sentry.python", "version": "2.18.0"}}).encode("utf-8")
    ev_bytes = json.dumps(event_dict).encode("utf-8")
    item_header = json.dumps({"type": "event", "length": len(ev_bytes)}).encode("utf-8")
    parts = [header, item_header, ev_bytes]
    for h, b in extra_items or []:
        parts.append(json.dumps(h).encode("utf-8"))
        parts.append(b)
    return b"\n".join(parts) + b"\n"


async def test_sentry_envelope_gzip_and_event_mapping(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    project, _key, raw_key = project_with_key
    ev_hex = uuid.uuid4().hex
    sentry_event = {
        "event_id": ev_hex,
        "timestamp": 1765800000.5,
        "level": "error",
        "environment": "production",
        "release": "my-service@2.1.0",
        "platform": "python",
        "exception": {
            "values": [
                {
                    "type": "KeyError",
                    "value": "'order_id'",
                    "stacktrace": {
                        "frames": [
                            {"filename": "/usr/lib/starlette/routing.py", "function": "app", "lineno": 70, "in_app": False},
                            {"filename": "app/orders.py", "function": "checkout", "lineno": 115, "context_line": "oid = data['order_id']", "in_app": True},
                        ]
                    },
                }
            ]
        },
        "request": {
            "url": "https://api.example.com/checkout",
            "method": "POST",
            "headers": {"Authorization": "Bearer top-secret", "Accept": "application/json"},
        },
        "user": {"id": "u_42", "username": "alice"},
        "tags": [["region", "eu-central"], ["tier", "pro"]],
        "breadcrumbs": {
            "values": [
                {"category": "http", "message": "POST /cart", "level": "info", "timestamp": 1765799999}
            ]
        },
    }

    # Include a session envelope item to ensure non-event items are safely accepted
    session_bytes = json.dumps({"sid": uuid.uuid4().hex, "status": "errored"}).encode("utf-8")
    envelope = _build_envelope(
        sentry_event,
        extra_items=[({"type": "session", "length": len(session_bytes)}, session_bytes)],
    )
    gz_body = gzip.compress(envelope)

    resp = await client.post(
        f"/api/{project.id}/envelope/",
        headers={
            "X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={raw_key}, sentry_client=sentry.python/2.18.0",
            "Content-Encoding": "gzip",
            "Content-Type": "application/x-sentry-envelope",
        },
        content=gz_body,
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == ev_hex

    issue = (await db_session.execute(select(Issue).where(Issue.project_id == project.id))).scalar_one()
    assert issue.title == "KeyError: 'order_id'"
    assert issue.culprit == "app/orders.py:checkout"
    assert issue.last_release == "my-service@2.1.0"

    ev = (await db_session.execute(select(Event).where(Event.issue_id == issue.id))).scalar_one()
    req_data = json.loads(ev.request_json or "{}")
    tags_data = json.loads(ev.tags_json or "{}")
    assert req_data["headers"]["Authorization"] == REDACTED
    assert tags_data["region"] == "eu-central"
    assert tags_data["tier"] == "pro"


async def test_sentry_store_query_key_cross_project_and_zip_bomb(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    project, _key, raw_key = project_with_key

    # 1. Cross-project IDOR rejected (wrong project_id)
    wrong_proj = await client.post(
        f"/api/{project.id + 999}/store/?sentry_key={raw_key}",
        json={"message": "should fail"},
    )
    assert wrong_proj.status_code == 401

    # 2. Classic /store/ with query param ?sentry_key=... succeeds
    ok = await client.post(
        f"/api/{project.id}/store/?sentry_key={raw_key}",
        json={
            "level": "warning",
            "platform": "javascript",
            "message": {"formatted": "Slow API call took 4200ms"},
            "environment": "staging",
        },
    )
    assert ok.status_code == 200
    assert len(ok.json()["id"]) == 32

    # 3. Zip-bomb guard rejects small gzip expanding past max_event_body_bytes (65536 in test_settings)
    bomb = gzip.compress(b"A" * 200_000)
    assert len(bomb) < 10_000  # small compressed size
    r_bomb = await client.post(
        f"/api/{project.id}/envelope/?sentry_key={raw_key}",
        headers={"Content-Encoding": "gzip"},
        content=bomb,
    )
    assert r_bomb.status_code == 413
