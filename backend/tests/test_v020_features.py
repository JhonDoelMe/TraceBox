from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import ApiKey
from app.services.bootstrap import ensure_initial_admin
from app.services.retention import purge_expired_key_reveals


async def _admin_headers(
    client: httpx.AsyncClient, db_session: AsyncSession, settings: Settings
) -> dict[str, str]:
    await ensure_initial_admin(db_session, settings)
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_api_key_48h_reveal_lock_and_expiry(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    headers = await _admin_headers(client, db_session, test_settings)

    proj = (
        await client.post(
            "/api/v1/projects",
            headers=headers,
            json={"name": "Demo", "slug": "demo-app", "platform": "python"},
        )
    ).json()
    pid = proj["id"]

    # Create two keys
    k1 = (
        await client.post(
            f"/api/v1/projects/{pid}/keys",
            headers=headers,
            json={"label": "k1", "key_type": "server"},
        )
    ).json()
    k2 = (
        await client.post(
            f"/api/v1/projects/{pid}/keys",
            headers=headers,
            json={"label": "k2", "key_type": "browser"},
        )
    ).json()

    assert k1["can_reveal"] is True
    assert k1["reveal_remaining_seconds"] > 47 * 3600

    # Reveal returns exact raw_key within 48h
    rev = await client.get(f"/api/v1/projects/{pid}/keys/{k1['id']}/reveal", headers=headers)
    assert rev.status_code == 200
    assert rev.json()["raw_key"] == k1["raw_key"]

    # Manual lock permanently erases encrypted preview while key remains active
    lock = await client.post(f"/api/v1/projects/{pid}/keys/{k1['id']}/lock", headers=headers)
    assert lock.status_code == 200
    assert lock.json()["can_reveal"] is False
    assert lock.json()["is_active"] is True

    rev_after_lock = await client.get(f"/api/v1/projects/{pid}/keys/{k1['id']}/reveal", headers=headers)
    assert rev_after_lock.status_code == 410

    # Simulate expiry (> 48h) for k2 and verify retention + reveal 410
    db_k2 = (await db_session.execute(select(ApiKey).where(ApiKey.id == k2["id"]))).scalar_one()
    db_k2.reveal_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db_session.commit()

    purged = await purge_expired_key_reveals(db_session)
    assert purged == 1
    rev_expired = await client.get(f"/api/v1/projects/{pid}/keys/{k2['id']}/reveal", headers=headers)
    assert rev_expired.status_code == 410


async def test_kpi_stats_test_event_bulk_actions_and_notes(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    headers = await _admin_headers(client, db_session, test_settings)

    proj = (
        await client.post(
            "/api/v1/projects",
            headers=headers,
            json={"name": "Fleet", "slug": "fleet-ops", "platform": "python"},
        )
    ).json()
    pid = proj["id"]
    key = (
        await client.post(
            f"/api/v1/projects/{pid}/keys",
            headers=headers,
            json={"label": "srv", "key_type": "server"},
        )
    ).json()

    # 1. Synthetic test-event endpoint
    test_ev = await client.post(f"/api/v1/projects/{pid}/test-event", headers=headers)
    assert test_ev.status_code == 202
    issue_id = test_ev.json()["issue_id"]

    # 2. Second distinct issue
    r_ing = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key["raw_key"]},
        json={"exception_type": "IOError", "message": "Disk full"},
    )
    assert r_ing.status_code == 202
    issue_id_2 = r_ing.json()["issue_id"]

    # 3. KPI stats
    stats = (await client.get(f"/api/v1/issues/stats?project_id={pid}", headers=headers)).json()
    assert stats["unresolved_count"] == 2
    assert stats["events_24h"] == 2
    assert stats["active_projects_count"] == 1

    # 4. Notes CRUD
    n_create = await client.post(
        f"/api/v1/issues/{issue_id}/notes",
        headers=headers,
        json={"body": "Checked on staging, preparing fix"},
    )
    assert n_create.status_code == 201
    note_id = n_create.json()["id"]
    assert n_create.json()["author_username"] == test_settings.admin_username

    notes_list = (await client.get(f"/api/v1/issues/{issue_id}/notes", headers=headers)).json()
    assert len(notes_list) == 1

    n_del = await client.delete(f"/api/v1/issues/{issue_id}/notes/{note_id}", headers=headers)
    assert n_del.status_code == 204

    # 5. Bulk resolve & delete
    bulk_res = await client.post(
        "/api/v1/issues/bulk",
        headers=headers,
        json={"issue_ids": [issue_id, issue_id_2], "action": "resolve"},
    )
    assert bulk_res.status_code == 200
    assert bulk_res.json()["affected"] == 2

    stats_after = (await client.get(f"/api/v1/issues/stats?project_id={pid}", headers=headers)).json()
    assert stats_after["unresolved_count"] == 0

    bulk_del = await client.post(
        "/api/v1/issues/bulk",
        headers=headers,
        json={"issue_ids": [issue_id_2], "action": "delete"},
    )
    assert bulk_del.status_code == 200
    assert bulk_del.json()["affected"] == 1


async def test_pwa_and_legal_public_routes(client: httpx.AsyncClient) -> None:
    for path, needle in [
        ("/manifest.json", "TraceBox"),
        ("/sw.js", "tracebox-v0.2.0"),
        ("/license", "MIT License"),
        ("/privacy", "MAXI-UA LLC"),
        ("/terms", "MAXI-UA LLC"),
    ]:
        resp = await client.get(path)
        assert resp.status_code == 200, path
        assert needle in resp.text, path

    icon = await client.get("/apple-touch-icon.png")
    assert icon.status_code == 200
    assert icon.content.startswith(b"\x89PNG\r\n\x1a\n")
