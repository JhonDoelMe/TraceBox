from __future__ import annotations

import hashlib
import hmac
import zipfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import ApiKey, Issue, Project
from app.services.bootstrap import ensure_initial_admin
from app.services.releases import parse_release_version, should_trigger_regression
from app.services.webhooks import sign_webhook_payload, validate_webhook_url


def test_release_semver_comparison_and_regression_rules() -> None:
    assert parse_release_version("v6.6.4") == (6, 6, 4)
    assert parse_release_version("my-app@6.6.5") == (6, 6, 5)

    # Resolved in 6.6.5: older (6.6.4) and equal (6.6.5) MUST NOT trigger regression
    assert should_trigger_regression(resolved_in_release="6.6.5", incoming_release="6.6.4") is False
    assert should_trigger_regression(resolved_in_release="6.6.5", incoming_release="6.6.5") is False
    assert should_trigger_regression(resolved_in_release="6.6.5", incoming_release=None) is False

    # Newer release (6.6.6) MUST trigger regression
    assert should_trigger_regression(resolved_in_release="6.6.5", incoming_release="6.6.6") is True
    assert should_trigger_regression(resolved_in_release="6.6.5", incoming_release="7.0.0") is True

    # Classic resolved without release -> always reopens
    assert should_trigger_regression(resolved_in_release=None, incoming_release="6.6.4") is True


def test_webhook_ssrf_guard_blocks_internal_and_metadata_targets() -> None:
    blocked = [
        "http://127.0.0.1:8090/hook",
        "http://localhost/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://172.17.0.1:8095/health/live",
        "http://192.168.1.1/admin",
        "http://[::1]/secret",
        "ftp://hooks.example.com/file",
        "https://user:pass@hooks.example.com/hook",
        "http://service.internal/api",
    ]
    for bad_url in blocked:
        with pytest.raises(ValueError):
            validate_webhook_url(bad_url, resolve_dns=False)

    # Public IP literal allowed
    assert validate_webhook_url("https://93.184.216.34/webhook", resolve_dns=False) == "https://93.184.216.34/webhook"


def test_webhook_hmac_signature() -> None:
    sig = sign_webhook_payload("whsec_demo", 1700000000, b'{"event":"test"}')
    expected = "sha256=" + hmac.new(b"whsec_demo", b'1700000000.{"event":"test"}', hashlib.sha256).hexdigest()
    assert sig == expected


async def test_release_aware_regression_end_to_end(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    _project, _key, raw_key = project_with_key

    # 1. Ingest event on v6.6.4
    r1 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"exception_type": "TimeoutError", "message": "sensor timeout", "release": "6.6.4"},
    )
    issue_id = r1.json()["issue_id"]

    # 2. Mark resolved in release 6.6.5
    r_res = await client.patch(
        f"/api/v1/issues/{issue_id}",
        headers=headers,
        json={"status": "resolved", "resolved_in_release": "6.6.5"},
    )
    assert r_res.status_code == 200
    assert r_res.json()["resolved_in_release"] == "6.6.5"

    # 3. Late event from older APK v6.6.4 arrives -> stays resolved, no false regression!
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"exception_type": "TimeoutError", "message": "sensor timeout", "release": "6.6.4"},
    )
    issue = (await db_session.execute(select(Issue).where(Issue.id == issue_id))).scalar_one()
    assert issue.status == "resolved"
    assert issue.is_regression is False
    assert issue.events_count == 2

    # 4. Event from newer release v6.6.6 arrives -> triggers genuine REGRESSION!
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"exception_type": "TimeoutError", "message": "sensor timeout", "release": "6.6.6"},
    )
    await db_session.refresh(issue)
    assert issue.status == "unresolved"
    assert issue.is_regression is True
    assert issue.resolved_in_release is None
    assert issue.events_count == 3


async def test_webhook_crud_rejects_ssrf_and_saves_public(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    project, _key, _raw_key = project_with_key

    # SSRF target blocked with 400
    bad = await client.post(
        f"/api/v1/projects/{project.id}/webhooks",
        headers=headers,
        json={"name": "Evil", "url": "http://127.0.0.1:8090/internal"},
    )
    assert bad.status_code == 400

    # Valid public IP webhook created with auto-generated signing secret
    good = await client.post(
        f"/api/v1/projects/{project.id}/webhooks",
        headers=headers,
        json={"name": "Alerts Hook", "url": "https://93.184.216.34/hook", "events": ["new_issue", "regression"]},
    )
    assert good.status_code == 201
    wh = good.json()
    assert wh["signing_secret"].startswith("whsec_")
    assert wh["has_secret"] is True

    # Toggle active & delete
    toggled = await client.patch(
        f"/api/v1/projects/{project.id}/webhooks/{wh['id']}",
        headers=headers,
        json={"is_active": False},
    )
    assert toggled.status_code == 200
    assert toggled.json()["is_active"] is False

    deleted = await client.delete(
        f"/api/v1/projects/{project.id}/webhooks/{wh['id']}",
        headers=headers,
    )
    assert deleted.status_code == 204


def test_build_install_zip_creates_clean_standalone_package(tmp_path: Path) -> None:
    import sys

    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    from build_install_zip import build_install_zip

    zip_path, sha, count = build_install_zip(output_dir=tmp_path)
    assert zip_path.is_file()
    assert len(sha) == 64
    assert count > 20
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "start.sh" in names
        assert "start.ps1" in names
        assert "backend/app/main.py" in names
        assert "frontend/index.html" in names
        assert "LICENSE" in names
        # No secrets, venvs, or tests inside install package
        assert not any(n.startswith(".env") and n != ".env.example" for n in names)
        assert not any(".venv/" in n or "/tests/" in n for n in names)
