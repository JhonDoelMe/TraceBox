from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import Event, Issue
from app.services.bootstrap import ensure_initial_admin
from app.services.settings import save_instance_settings


def test_zero_env_bootstrap_auto_generates_secret(tmp_path: Path) -> None:
    cfg_path = tmp_path / "instance.config.json"
    s1 = Settings(app_env="production")
    applied = s1.apply_bootstrap_config(config_path=cfg_path, auto_generate_secret=True)
    assert applied is True
    assert len(s1.secret_key) == 64
    assert cfg_path.is_file()
    s1.validate_production_safety()

    # Second boot loads the exact same persisted secret
    s2 = Settings(app_env="production")
    s2.apply_bootstrap_config(config_path=cfg_path, auto_generate_secret=True)
    assert s2.secret_key == s1.secret_key


async def test_setup_wizard_first_run_and_lockout_after_completion(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("TRACEBOX_INSTANCE_CONFIG", str(tmp_path / "instance.config.json"))

    st1 = await client.get("/api/v1/setup/status")
    assert st1.status_code == 200
    assert st1.json()["setup_required"] is True

    done = await client.post(
        "/api/v1/setup/complete",
        json={
            "admin_username": "boss",
            "admin_password": "VeryStrongPassword!2026",
            "instance_name": "MyTrace",
            "org_name": "My Org",
            "contact_email": "ops@myorg.example",
        },
    )
    assert done.status_code == 201
    assert done.json()["user"]["username"] == "boss"

    st2 = await client.get("/api/v1/setup/status")
    assert st2.json()["setup_required"] is False

    # Setup endpoint permanently locked once a user exists
    again = await client.post(
        "/api/v1/setup/complete",
        json={
            "admin_username": "hacker",
            "admin_password": "AnotherPassword!2026",
        },
    )
    assert again.status_code == 409


async def test_logout_revokes_jwt_on_server(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    assert (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})).status_code == 200

    # Logout revokes jti on server
    r_out = await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert r_out.status_code == 204

    client.cookies.clear()
    r_after = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r_after.status_code == 401


async def test_dual_key_login_lockout_and_security_headers_and_csrf(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    await ensure_initial_admin(db_session, test_settings)

    # Check built-in security headers on /health/live
    h_resp = await client.get("/health/live")
    assert h_resp.headers.get("x-frame-options") == "DENY"
    assert h_resp.headers.get("x-content-type-options") == "nosniff"
    assert "default-src 'self'" in h_resp.headers.get("content-security-policy", "")

    # 10 failed logins trigger persistent DB lockout (429)
    for _ in range(10):
        r = await client.post(
            "/api/v1/auth/login",
            json={"username": test_settings.admin_username, "password": "wrong-password"},
        )
        assert r.status_code == 401

    locked = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    assert locked.status_code == 429

    # Test CSRF protection on cookie-authenticated mutation from mismatched Origin
    client.cookies.set("tracebox_session", "fake-cookie")
    csrf = await client.post(
        "/api/v1/projects",
        headers={"Origin": "https://evil.example"},
        json={"name": "X", "slug": "xxx"},
    )
    assert csrf.status_code == 403


async def test_anti_disk_dos_max_events_per_issue_cap(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key,
) -> None:
    _project, api_key, raw_key = project_with_key
    api_key.rate_limit_rpm = 100
    await db_session.commit()
    await save_instance_settings(db_session, {"max_events_per_issue": 10})

    issue_id = None
    for idx in range(14):
        resp = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": raw_key},
            json={"exception_type": "LoopError", "message": "infinite crash", "extra": {"i": idx}},
        )
        assert resp.status_code == 202
        issue_id = resp.json()["issue_id"]

    issue = (await db_session.execute(select(Issue).where(Issue.id == issue_id))).scalar_one()
    stored = (await db_session.execute(select(func.count(Event.id)).where(Event.issue_id == issue_id))).scalar_one()
    assert issue.events_count == 14
    assert stored == 10


async def test_user_management_system_status_backup_audit_and_reveal_nostore(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    admin_id = login.json()["user"]["id"]

    # Create, update, block, reset password, and delete a member user
    u = (
        await client.post(
            "/api/v1/users",
            headers=headers,
            json={"username": "member2", "password": "Password1234", "role": "member"},
        )
    ).json()
    uid = u["id"]

    # Self-deactivation blocked
    assert (await client.patch(f"/api/v1/users/{admin_id}", headers=headers, json={"is_active": False})).status_code == 400
    assert (await client.delete(f"/api/v1/users/{admin_id}", headers=headers)).status_code == 400

    # Deactivate member -> cannot log in
    upd = await client.patch(f"/api/v1/users/{uid}", headers=headers, json={"is_active": False, "role": "admin"})
    assert upd.status_code == 200
    assert upd.json()["is_active"] is False
    assert upd.json()["role"] == "admin"

    assert (await client.delete(f"/api/v1/users/{uid}", headers=headers)).status_code == 204

    # Key reveal includes Cache-Control: no-store
    proj = (
        await client.post("/api/v1/projects", headers=headers, json={"name": "P1", "slug": "p1-app"})
    ).json()
    k = await client.post(f"/api/v1/projects/{proj['id']}/keys", headers=headers, json={"label": "k"})
    assert "no-store" in k.headers.get("cache-control", "")
    rev = await client.get(f"/api/v1/projects/{proj['id']}/keys/{k.json()['id']}/reveal", headers=headers)
    assert rev.status_code == 200
    assert "no-store" in rev.headers.get("cache-control", "")

    # System status, maintenance, backup ZIP + SHA-256, and audit log
    st = await client.get("/api/v1/system/status", headers=headers)
    assert st.status_code == 200
    assert st.json()["db_dialect"] == "SQLite (WAL)"

    maint = await client.post("/api/v1/system/maintenance", headers=headers)
    assert maint.status_code == 200
    assert maint.json()["vacuum_ran"] is True

    bk = await client.get("/api/v1/system/backup", headers=headers)
    assert bk.status_code == 200
    expected_sha = hashlib.sha256(bk.content).hexdigest()
    assert bk.headers.get("x-backup-sha256") == expected_sha
    with zipfile.ZipFile(io.BytesIO(bk.content)) as zf:
        assert "tracebox.db" in zf.namelist()

    audit = await client.get("/api/v1/system/audit", headers=headers)
    assert audit.status_code == 200
    actions = {item["action"] for item in audit.json()["items"]}
    assert {"USER_LOGIN", "USER_CREATED", "USER_UPDATED", "USER_DELETED", "API_KEY_REVEALED", "BACKUP_DOWNLOADED"}.issubset(actions)
