from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.services.bootstrap import ensure_initial_admin


async def _login_admin(
    client: httpx.AsyncClient, db_session: AsyncSession, settings: Settings
) -> dict[str, str]:
    await ensure_initial_admin(db_session, settings)
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def test_auth_login_me_change_password_and_user_roles(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    await ensure_initial_admin(db_session, test_settings)

    # Unauthenticated blocked
    r_unauth = await client.get("/api/v1/auth/me")
    assert r_unauth.status_code == 401

    # Login sets cookie & returns token
    r_login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    assert r_login.status_code == 200
    old_token = r_login.json()["access_token"]

    r_me = await client.get("/api/v1/auth/me")
    assert r_me.status_code == 200
    assert r_me.json()["username"] == test_settings.admin_username

    # Admin creates a member user
    r_create = await client.post(
        "/api/v1/users",
        json={"username": "viewer1", "password": "ViewerPassword123", "role": "member"},
    )
    assert r_create.status_code == 201
    assert r_create.json()["role"] == "member"

    # Change admin password invalidates old bearer token
    r_pwd = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": test_settings.admin_password,
            "new_password": "NewStrongPassword!99",
        },
    )
    assert r_pwd.status_code == 204

    client.cookies.clear()
    r_old = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_token}"})
    assert r_old.status_code == 401

    # Member can create own project (201) but cannot manage users (403)
    r_mem_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "viewer1", "password": "ViewerPassword123"},
    )
    assert r_mem_login.status_code == 200
    r_own_proj = await client.post(
        "/api/v1/projects",
        json={"name": "Own Proj", "slug": "own-proj", "platform": "python"},
    )
    assert r_own_proj.status_code == 201
    assert r_own_proj.json()["can_manage"] is True
    assert (await client.get("/api/v1/users")).status_code == 403


async def test_projects_keys_and_issues_end_to_end(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    headers = await _login_admin(client, db_session, test_settings)

    # 1. Create project
    r_proj = await client.post(
        "/api/v1/projects",
        headers=headers,
        json={"name": "Demo App", "slug": "demo-app", "platform": "python", "retention_days": 45},
    )
    assert r_proj.status_code == 201
    proj_id = r_proj.json()["id"]

    # 2. Generate API key
    r_key = await client.post(
        f"/api/v1/projects/{proj_id}/keys",
        headers=headers,
        json={"label": "prod-backend", "key_type": "server", "rate_limit_rpm": 60},
    )
    assert r_key.status_code == 201
    raw_key = r_key.json()["raw_key"]
    key_id = r_key.json()["id"]
    assert raw_key.startswith("tbx_")

    # 3. Ingest two events for the same issue
    ev_payload = {
        "level": "error",
        "environment": "production",
        "release": "6.6.4",
        "platform": "python",
        "exception_type": "RuntimeError",
        "message": "Generator sensor timeout",
        "stacktrace": [
            {"filename": "app/sensors.py", "function": "read_temp", "lineno": 21, "in_app": True}
        ],
        "tags": {"facility": "kyiv-01"},
    }
    r_ing1 = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key}, json=ev_payload)
    r_ing2 = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key}, json=ev_payload)
    assert r_ing1.status_code == 202
    assert r_ing2.status_code == 202
    issue_id = r_ing1.json()["issue_id"]

    # 4. List issues with search filter
    r_list = await client.get(
        f"/api/v1/issues?project_id={proj_id}&status=unresolved&q=sensor",
        headers=headers,
    )
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["total"] == 1
    assert body["items"][0]["events_count"] == 2
    assert body["items"][0]["project_slug"] == "demo-app"

    # 5. Fetch issue detail + sparkline + events list
    r_det = await client.get(f"/api/v1/issues/{issue_id}", headers=headers)
    assert r_det.status_code == 200
    det = r_det.json()
    assert len(det["sparkline_24h"]) == 24
    assert det["total_stored_events"] == 2
    assert det["latest_event"]["tags"]["facility"] == "kyiv-01"

    r_evs = await client.get(f"/api/v1/issues/{issue_id}/events", headers=headers)
    assert r_evs.status_code == 200
    assert r_evs.json()["total"] == 2

    # 6. Resolve issue, then verify status update
    r_res = await client.patch(
        f"/api/v1/issues/{issue_id}",
        headers=headers,
        json={"status": "resolved"},
    )
    assert r_res.status_code == 200
    assert r_res.json()["status"] == "resolved"

    # 7. Revoke API key -> ingest now fails with 401
    r_rev = await client.post(
        f"/api/v1/projects/{proj_id}/keys/{key_id}/revoke",
        headers=headers,
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["is_active"] is False

    r_blocked = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key}, json=ev_payload)
    assert r_blocked.status_code == 401


async def test_web_ui_static_routes(client: httpx.AsyncClient) -> None:
    r_index = await client.get("/")
    assert r_index.status_code == 200
    assert "TraceBox" in r_index.text

    r_fav = await client.get("/favicon.svg")
    assert r_fav.status_code == 200
    assert "<svg" in r_fav.text
