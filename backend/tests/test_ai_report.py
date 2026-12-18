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
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_bulk_ai_report_clustering_trimming_and_isolation(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    admin_hdrs = await _login_admin(client, db_session, test_settings)

    # Create project + API key
    r_proj = await client.post(
        "/api/v1/projects",
        headers=admin_hdrs,
        json={"name": "DemoApp", "slug": "demo-app", "platform": "python"},
    )
    assert r_proj.status_code == 201
    proj_id = r_proj.json()["id"]

    r_key = await client.post(
        f"/api/v1/projects/{proj_id}/keys",
        headers=admin_hdrs,
        json={"label": "ingest", "key_type": "server"},
    )
    assert r_key.status_code == 201
    api_key = r_key.json()["raw_key"]

    # Ingest 2 similar iOS Safari Load failed network errors + 1 distinct backend error
    ua_ios = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) Safari/604.1"
    for path in ("/api/v1/facilities", "/api/v1/generator?generator_id=1"):
        r_ev = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": api_key},
            json={
                "level": "warning",
                "environment": "production",
                "release": "6.6.8",
                "exception_type": "ApiNetworkError",
                "message": f"Fetch GET {path} failed: Load failed",
                "culprit": f"GET {path}",
                "request": {
                    "method": "GET",
                    "url": path,
                    "user_agent": ua_ios,
                    "viewport": "440x796",
                    "headers": {"cf-ray": "noisy-cf-header", "accept-encoding": "gzip"},
                },
            },
        )
        assert r_ev.status_code == 202

    r_err = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json={
            "level": "error",
            "environment": "production",
            "release": "6.6.8",
            "exception_type": "TimeoutError",
            "message": "alerts.in.ua timeout",
            "stacktrace": [
                {"filename": "/app/backend/alert_service.py", "function": "fetch_alert", "lineno": 487, "in_app": True}
            ],
            "breadcrumbs": [
                {"timestamp": "2026-12-18T12:00:00Z", "category": "http", "message": "GET alerts.in.ua"}
            ],
        },
    )
    assert r_err.status_code == 202

    r_list = await client.get("/api/v1/issues?status=all", headers=admin_hdrs)
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) == 3
    all_ids = [it["id"] for it in items]

    # Add a team note to the error issue
    err_issue_id = next(it["id"] for it in items if "alerts.in.ua" in it["title"])
    r_note = await client.post(
        f"/api/v1/issues/{err_issue_id}/notes",
        headers=admin_hdrs,
        json={"body": "Перевірити таймаут клієнта"},
    )
    assert r_note.status_code == 201

    # 1) Bulk AI report WITH clustering -> 3 issues collapsed into 2 clusters
    r_rep = await client.post(
        "/api/v1/issues/ai-report",
        headers=admin_hdrs,
        json={"issue_ids": all_ids, "group_similar": True},
    )
    assert r_rep.status_code == 200
    data = r_rep.json()
    assert data["issues_count"] == 3
    assert data["clusters_count"] == 2
    assert data["total_events"] == 3
    assert data["approx_tokens"] > 0
    md = data["markdown"]
    assert "Кластер із 2 схожих інцидентів" in md
    assert "alert_service.py:487" in md
    assert "Перевірити таймаут клієнта" in md
    assert "GET alerts.in.ua" in md
    # Noisy headers must be stripped
    assert "noisy-cf-header" not in md
    assert "accept-encoding" not in md

    # 2) Bulk AI report WITHOUT clustering -> 3 separate blocks
    r_flat = await client.post(
        "/api/v1/issues/ai-report",
        headers=admin_hdrs,
        json={"issue_ids": all_ids, "group_similar": False},
    )
    assert r_flat.status_code == 200
    assert r_flat.json()["clusters_count"] == 3

    # 3) Reports tab AI Markdown endpoint
    r_tab = await client.get(
        f"/api/v1/reports/ai-markdown?project_id={proj_id}&days=7&status=all",
        headers=admin_hdrs,
    )
    assert r_tab.status_code == 200
    assert r_tab.json()["issues_count"] == 3
    assert r_tab.json()["clusters_count"] == 2

    # 4) Multi-tenant isolation: newly created user with no project access gets 0 issues
    r_u = await client.post(
        "/api/v1/users",
        headers=admin_hdrs,
        json={"username": "outsider", "password": "Password123!", "role": "user"},
    )
    assert r_u.status_code == 201
    r_ul = await client.post(
        "/api/v1/auth/login",
        json={"username": "outsider", "password": "Password123!"},
    )
    assert r_ul.status_code == 200
    outsider_hdrs = {"Authorization": f"Bearer {r_ul.json()['access_token']}"}

    r_iso = await client.post(
        "/api/v1/issues/ai-report",
        headers=outsider_hdrs,
        json={"issue_ids": all_ids, "group_similar": True},
    )
    assert r_iso.status_code == 200
    assert r_iso.json()["issues_count"] == 0
    assert "alerts.in.ua" not in r_iso.json()["markdown"]
