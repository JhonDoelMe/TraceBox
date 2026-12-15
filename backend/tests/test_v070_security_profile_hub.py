from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.services.sanitizer import REDACTED, sanitize_string, sanitize_value


def test_zero_leak_sanitizer_deep_patterns():
    # JWT, URL credentials, query secrets, provider keys, PEM key, inline kv, Luhn card
    dirty = (
        "db=postgresql+asyncpg://admin:SuperSecret99@db.local:5432/prod "
        "url=https://api.example.com/hook?token=abc123456&safe=1&sentry_key=tbx_xyz "
        "jwt=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c "
        "tg=123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw "
        "google=GOCSPX-abcDEF1234567890 "
        "aws=AKIAIOSFODNN7EXAMPLE "
        "github=ghp_1234567890abcdefghij1234567890abcd "
        "password=MyInlinePassword123 "
        "card=4111-1111-1111-1111 "
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0\n-----END PRIVATE KEY-----"
    )
    cleaned = sanitize_string(dirty)
    for secret in (
        "SuperSecret99",
        "abc123456",
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw",
        "GOCSPX-abcDEF1234567890",
        "AKIAIOSFODNN7EXAMPLE",
        "ghp_1234567890abcdefghij1234567890abcd",
        "MyInlinePassword123",
        "4111-1111-1111-1111",
        "MIIEvQIBADANBgkqhkiG9w0",
    ):
        assert secret not in cleaned, f"Secret leaked: {secret}"

    # Host & safe query param remain intact for debugging
    assert "db.local:5432/prod" in cleaned
    assert "safe=1" in cleaned
    assert REDACTED in cleaned

    # Custom literal patterns
    custom_out = sanitize_value(
        {"msg": "Internal prefix corp_secret_999 leaked"},
        extra_patterns=["corp_secret_999"],
    )
    assert "corp_secret_999" not in custom_out["msg"]
    assert REDACTED in custom_out["msg"]


@pytest.mark.asyncio
async def test_rich_profile_logout_all_and_sanitizer_tester(client: AsyncClient, db_session, test_settings):
    from app.services.bootstrap import ensure_initial_admin

    await ensure_initial_admin(db_session, test_settings)
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    assert login_res.status_code == 200
    admin_headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

    # 1. Profile summary returns session metadata, stats, and recent activity
    prof_res = await client.get("/api/v1/auth/profile", headers=admin_headers)
    assert prof_res.status_code == 200
    prof = prof_res.json()
    assert prof["username"] == "admin"
    assert prof["role"] == "admin"
    assert prof["last_login_at"] is not None
    assert prof["session_jti_prefix"]
    assert prof["session_expires_at"] is not None
    assert isinstance(prof["recent_activity"], list)

    # 2. Admin sanitizer tester works on JSON & raw strings + custom patterns
    test_res = await client.post(
        "/api/v1/system/test-sanitizer",
        headers=admin_headers,
        json={
            "sample": '{"dsn": "redis://:TopSecretPass@10.0.0.5:6379/0", "note": "MY_CUSTOM_FLAG"}',
            "extra_patterns": "MY_CUSTOM_FLAG",
        },
    )
    assert test_res.status_code == 200
    body = test_res.json()
    assert body["parsed_as_json"] is True
    assert body["redactions_count"] >= 2
    assert "TopSecretPass" not in str(body["sanitized"])
    assert "MY_CUSTOM_FLAG" not in str(body["sanitized"])

    # 3. Logout-all immediately invalidates current JWT
    lo_res = await client.post("/api/v1/auth/logout-all", headers=admin_headers)
    assert lo_res.status_code == 204

    me_after = await client.get("/api/v1/auth/me", headers=admin_headers)
    assert me_after.status_code == 401


@pytest.mark.asyncio
async def test_public_downloads_guides_and_sdk_allowlist(client: AsyncClient):
    # Public pages accessible WITHOUT authentication
    dl_page = await client.get("/downloads")
    assert dl_page.status_code == 200
    assert "tracebox.py" in dl_page.text
    assert "tracebox.js" in dl_page.text
    assert "tracebox.php" in dl_page.text
    assert "tracebox-node.js" in dl_page.text

    guides_page = await client.get("/guides")
    assert guides_page.status_code == 200
    assert "Python / FastAPI" in guides_page.text
    assert "PHP / WordPress" in guides_page.text
    assert "Node.js / Express" in guides_page.text

    # JSON catalog
    cat = await client.get("/api/v1/downloads/catalog")
    assert cat.status_code == 200
    ids = {item["id"] for item in cat.json()["items"]}
    assert {"python-sdk", "js-sdk", "php-sdk", "node-sdk", "docker-compose", "nginx-example"}.issubset(ids)

    # Allowlisted downloads work
    for fid in ("python-sdk", "js-sdk", "php-sdk", "node-sdk"):
        r = await client.get(f"/downloads/file/{fid}")
        assert r.status_code == 200
        assert len(r.content) > 500
        assert r.headers.get("x-content-type-options") == "nosniff"

    # Embeddable JS SDK has CORS *
    js_cdn = await client.get("/sdk/tracebox.js")
    assert js_cdn.status_code == 200
    assert js_cdn.headers.get("access-control-allow-origin") == "*"
    assert "TraceBox" in js_cdn.text

    # Path traversal / unknown file IDs are strictly rejected with 404
    bad = await client.get("/downloads/file/../../etc/passwd")
    assert bad.status_code == 404
    bad2 = await client.get("/downloads/file/instance.config.json")
    assert bad2.status_code == 404
