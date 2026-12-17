from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest


async def _ensure_admin_and_login(client: httpx.AsyncClient) -> None:
    setup = await client.post(
        "/api/v1/setup/complete",
        json={
            "admin_username": "admin",
            "admin_password": "TestAdminPassword123!",
            "instance_name": "TraceBox",
            "org_name": "TraceBox Test",
        },
    )
    if setup.status_code == 201:
        return
    res = await client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "TestAdminPassword123!"},
    )
    assert res.status_code == 200, res.text


async def _login_admin(client: httpx.AsyncClient) -> None:
    await _ensure_admin_and_login(client)


@pytest.mark.asyncio
async def test_manual_registration_role_user_and_rbac(client: httpx.AsyncClient, test_settings):
    # Admin creates two projects and ingests an event into each
    await _login_admin(client)
    p1 = (await client.post("/api/v1/projects", json={"name": "Alpha", "slug": "alpha"})).json()
    p2 = (await client.post("/api/v1/projects", json={"name": "Beta", "slug": "beta"})).json()
    k1 = (await client.post(f"/api/v1/projects/{p1['id']}/keys", json={"label": "k1"})).json()["raw_key"]
    k2 = (await client.post(f"/api/v1/projects/{p2['id']}/keys", json={"label": "k2"})).json()["raw_key"]

    e1 = (await client.post("/api/v1/ingest", json={"message": "Alpha err"}, headers={"X-API-Key": k1})).json()
    e2 = (await client.post("/api/v1/ingest", json={"message": "Beta err"}, headers={"X-API-Key": k2})).json()
    await client.post("/api/v1/auth/logout")

    # Public self-registration always creates role='user'
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "username": "newdev",
            "email": "newdev@example.com",
            "full_name": "New Dev",
            "password": "StrongPassword123!",
        },
    )
    assert reg.status_code == 201, reg.text
    reg_data = reg.json()
    assert reg_data["user"]["role"] == "user"
    assert reg_data["user"]["email"] == "newdev@example.com"
    assert reg_data["user"]["all_projects_access"] is False
    assert reg_data["user"]["project_ids"] == []
    new_uid = reg_data["user"]["id"]

    # Zero-trust: freshly registered user sees NO projects and NO issues until admin grants access
    assert (await client.get("/api/v1/projects")).json() == []
    issues_empty = await client.get("/api/v1/issues")
    assert issues_empty.status_code == 200
    assert issues_empty.json()["items"] == []
    assert (await client.get(f"/api/v1/issues/{e1['issue_id']}")).status_code == 403
    assert (await client.post(f"/api/v1/issues/{e1['issue_id']}/notes", json={"body": "Unauthorized"})).status_code == 403
    assert (await client.patch(f"/api/v1/issues/{e1['issue_id']}", json={"status": "resolved"})).status_code == 403
    assert (await client.post("/api/v1/issues/bulk", json={"issue_ids": [e1["issue_id"]], "action": "resolve"})).status_code == 403
    assert (await client.get("/api/v1/users")).status_code == 403

    # Self-service workspace: user creates own project, manages keys, ingests & resolves own issues
    own_p_res = await client.post("/api/v1/projects", json={"name": "My Personal App", "slug": "my-personal-app"})
    assert own_p_res.status_code == 201, own_p_res.text
    own_p = own_p_res.json()
    assert own_p["owner_id"] == new_uid
    assert own_p["can_manage"] is True
    own_key_res = await client.post(f"/api/v1/projects/{own_p['id']}/keys", json={"label": "own-key"})
    assert own_key_res.status_code == 201, own_key_res.text
    own_key = own_key_res.json()["raw_key"]
    own_ev = (await client.post("/api/v1/ingest", json={"message": "Own app bug"}, headers={"X-API-Key": own_key})).json()
    assert (await client.patch(f"/api/v1/issues/{own_ev['issue_id']}", json={"status": "resolved"})).status_code == 200
    assert (await client.delete(f"/api/v1/issues/{own_ev['issue_id']}")).status_code == 204
    # Still cannot manage or view admin's Alpha/Beta projects
    assert (await client.get(f"/api/v1/projects/{p1['id']}/keys")).status_code == 403
    assert (await client.delete(f"/api/v1/projects/{own_p['id']}")).status_code == 204

    # Can log in by email as well
    await client.post("/api/v1/auth/logout")
    login_email = await client.post(
        "/api/v1/auth/login",
        json={"username": "newdev@example.com", "password": "StrongPassword123!"},
    )
    assert login_email.status_code == 200

    # Admin grants newdev access to Project Alpha (still role='user')
    await client.post("/api/v1/auth/logout")
    await _login_admin(client)
    grant = await client.patch(
        f"/api/v1/users/{new_uid}",
        json={"all_projects_access": False, "project_ids": [p1["id"]]},
    )
    assert grant.status_code == 200, grant.text

    # Role 'user' with Alpha access can view Alpha & add notes, but still CANNOT resolve or see Beta
    await client.post("/api/v1/auth/logout")
    assert (await client.post("/api/v1/auth/login", json={"username": "newdev", "password": "StrongPassword123!"})).status_code == 200
    assert [p["id"] for p in (await client.get("/api/v1/projects")).json()] == [p1["id"]]
    assert (await client.post(f"/api/v1/issues/{e1['issue_id']}/notes", json={"body": "Investigating"})).status_code == 201
    assert (await client.patch(f"/api/v1/issues/{e1['issue_id']}", json={"status": "resolved"})).status_code == 403
    assert (await client.get(f"/api/v1/issues/{e2['issue_id']}")).status_code == 403

    # Admin promotes newdev to 'member' on Project Alpha only
    await client.post("/api/v1/auth/logout")
    await _login_admin(client)
    upd = await client.patch(
        f"/api/v1/users/{new_uid}",
        json={"role": "member", "all_projects_access": False, "project_ids": [p1["id"]]},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["role"] == "member"
    assert upd.json()["all_projects_access"] is False
    assert upd.json()["project_ids"] == [p1["id"]]

    # Log back in as newdev: sees Alpha only, can resolve Alpha issue, 403 on Beta
    await client.post("/api/v1/auth/logout")
    assert (await client.post("/api/v1/auth/login", json={"username": "newdev", "password": "StrongPassword123!"})).status_code == 200

    projs = (await client.get("/api/v1/projects")).json()
    assert [p["id"] for p in projs] == [p1["id"]]
    assert (await client.get(f"/api/v1/issues/{e1['issue_id']}")).status_code == 200
    assert (await client.get(f"/api/v1/issues/{e2['issue_id']}")).status_code == 403
    assert (await client.patch(f"/api/v1/issues/{e1['issue_id']}", json={"status": "resolved"})).status_code == 200
    assert (await client.patch(f"/api/v1/issues/{e2['issue_id']}", json={"status": "resolved"})).status_code == 403


@pytest.mark.asyncio
async def test_google_oauth_registration_and_unlink(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch):
    await _login_admin(client)
    upd = await client.put(
        "/api/v1/settings",
        json={
            "allow_self_registration": True,
            "google_oauth_enabled": True,
            "google_client_id": "test-client-id.apps.googleusercontent.com",
            "google_client_secret": "GOCSPX-super-secret-value",
        },
    )
    assert upd.status_code == 200, upd.text
    cfg = upd.json()
    assert cfg["google_oauth_enabled"] is True
    assert cfg["google_client_secret_set"] is True
    assert "GOCSPX-super-secret-value" not in upd.text

    providers = (await client.get("/api/v1/auth/providers")).json()
    assert providers["google_enabled"] is True
    assert providers["allow_self_registration"] is True

    await client.post("/api/v1/auth/logout")

    # Start Google OAuth flow
    start = await client.get("/api/v1/auth/google/start?mode=login", follow_redirects=False)
    assert start.status_code == 302
    loc = start.headers["location"]
    assert loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    state_val = parse_qs(urlparse(loc).query)["state"][0]

    # Mock httpx.AsyncClient for token + userinfo calls
    class _MockResp:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class _MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            assert "oauth2.googleapis.com/token" in url
            return _MockResp({"access_token": "mock-google-token"})

        async def get(self, url, **kwargs):
            assert "openidconnect.googleapis.com/v1/userinfo" in url
            return _MockResp(
                {
                    "sub": "google-sub-12345",
                    "email": "guser@example.com",
                    "email_verified": True,
                    "name": "Google User",
                    "picture": "https://example.com/avatar.png",
                }
            )

    monkeypatch.setattr("app.routers.auth.httpx.AsyncClient", _MockAsyncClient)

    cb = await client.get(
        f"/api/v1/auth/google/callback?code=fake-code&state={state_val}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert cb.headers["location"] == "/?oauth=registered"

    # Verify auto-registered Google user is logged in as role='user'
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["email"] == "guser@example.com"
    assert me["role"] == "user"
    assert me["auth_provider"] == "google"
    assert me["google_linked"] is True

    # Cannot unlink Google before setting local password
    assert (await client.post("/api/v1/auth/google/unlink")).status_code == 400

    # Set local password -> then unlink Google succeeds
    assert (await client.post("/api/v1/auth/set-password", json={"new_password": "LocalPassword123!"})).status_code == 204
    unlinked = await client.post("/api/v1/auth/google/unlink")
    assert unlinked.status_code == 200
    assert unlinked.json()["google_linked"] is False
    assert unlinked.json()["auth_provider"] == "local"
