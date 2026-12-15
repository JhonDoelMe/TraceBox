from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.services.bootstrap import ensure_initial_admin
from app.services.notifications import reset_notification_cooldown


@pytest.mark.asyncio
async def test_in_app_notifications_auto_triggered_on_new_issue_and_regression(
    client: AsyncClient, db_session, test_settings, monkeypatch
):
    reset_notification_cooldown()
    await ensure_initial_admin(db_session, test_settings)

    # Avoid real network calls in background Web Push
    monkeypatch.setattr(
        "app.services.notifications._send_webpush_sync",
        lambda *args, **kwargs: (True, 201),
    )

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # Set cooldown to 0 so regression notifies immediately in test
    await client.put(
        "/api/v1/settings",
        headers=headers,
        json={"notify_enabled": True, "notify_min_level": "error", "notify_cooldown_seconds": 0},
    )

    proj = (
        await client.post("/api/v1/projects", headers=headers, json={"name": "NotifyApp", "slug": "notify-app", "platform": "python"})
    ).json()
    key = (
        await client.post(f"/api/v1/projects/{proj['id']}/keys", headers=headers, json={"label": "srv", "key_type": "server"})
    ).json()

    # 1. Ingest new error -> creates unread notification
    ing = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key["raw_key"]},
        json={"level": "error", "exception_type": "RuntimeError", "message": "Boom in payment", "release": "1.0.0"},
    )
    assert ing.status_code == 202
    issue_id = ing.json()["issue_id"]

    # Low-level info event should be filtered out (min_level=error)
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key["raw_key"]},
        json={"level": "info", "exception_type": "InfoNote", "message": "Just info"},
    )

    notifs = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert notifs["unread_count"] == 1
    assert notifs["items"][0]["event_type"] == "new_issue"
    assert notifs["items"][0]["issue_id"] == issue_id

    # 2. Mark single notification read
    nid = notifs["items"][0]["id"]
    r_read = await client.post(f"/api/v1/notifications/{nid}/read", headers=headers)
    assert r_read.status_code == 204
    assert (await client.get("/api/v1/notifications", headers=headers)).json()["unread_count"] == 0

    # 3. Resolve issue -> newer release triggers regression notification
    await client.patch(
        f"/api/v1/issues/{issue_id}",
        headers=headers,
        json={"status": "resolved", "resolved_in_release": "1.0.0"},
    )
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key["raw_key"]},
        json={"level": "error", "exception_type": "RuntimeError", "message": "Boom in payment", "release": "1.1.0"},
    )
    notifs2 = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert notifs2["unread_count"] == 1
    assert notifs2["items"][0]["event_type"] == "regression"

    # 4. Mark all read + clear
    ma = await client.post("/api/v1/notifications/read-all", headers=headers)
    assert ma.status_code == 200
    assert ma.json()["marked_read"] == 1

    cl = await client.delete("/api/v1/notifications/clear", headers=headers)
    assert cl.status_code == 204
    assert (await client.get("/api/v1/notifications", headers=headers)).json()["total"] == 0


@pytest.mark.asyncio
async def test_webpush_vapid_subscribe_test_and_unsubscribe(
    client: AsyncClient, db_session, test_settings, monkeypatch
):
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # 1. Auto-generates & persists VAPID public key
    v1 = (await client.get("/api/v1/notifications/vapid-public-key", headers=headers)).json()
    v2 = (await client.get("/api/v1/notifications/vapid-public-key", headers=headers)).json()
    assert len(v1["public_key"]) >= 60
    assert v1["public_key"] == v2["public_key"]

    # 2. Rejects non-HTTPS endpoint
    bad = await client.post(
        "/api/v1/notifications/subscribe",
        headers=headers,
        json={"endpoint": "http://insecure.example/push", "keys": {"p256dh": "A" * 20, "auth": "B" * 16}},
    )
    assert bad.status_code == 400

    # 3. Valid HTTPS subscription + mocked Web Push delivery
    sub = await client.post(
        "/api/v1/notifications/subscribe",
        headers=headers,
        json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/demo-endpoint-123",
            "keys": {"p256dh": "B" * 40, "auth": "A" * 22},
        },
    )
    assert sub.status_code == 201
    assert sub.json()["subscriptions_count"] == 1

    pushed = []

    def fake_webpush(sub_info, payload_json, priv_pem, vapid_sub):
        pushed.append((sub_info["endpoint"], payload_json))
        return True, 201

    monkeypatch.setattr("app.services.notifications._send_webpush_sync", fake_webpush)
    test_res = await client.post("/api/v1/notifications/test-push", headers=headers)
    assert test_res.status_code == 200
    assert test_res.json()["sent"] == 1
    assert test_res.json()["in_app_created"] is True
    assert len(pushed) == 1

    # 4. Unsubscribe
    unsub = await client.post(
        "/api/v1/notifications/unsubscribe",
        headers=headers,
        json={"endpoint": "https://fcm.googleapis.com/fcm/send/demo-endpoint-123"},
    )
    assert unsub.status_code == 200
    assert unsub.json()["subscriptions_count"] == 0


@pytest.mark.asyncio
async def test_pdf_reports_summary_and_export(client: AsyncClient, db_session, test_settings):
    await ensure_initial_admin(db_session, test_settings)
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    proj = (
        await client.post("/api/v1/projects", headers=headers, json={"name": "PDF Проєкт", "slug": "pdf-proj", "platform": "python"})
    ).json()
    key = (
        await client.post(f"/api/v1/projects/{proj['id']}/keys", headers=headers, json={"label": "srv", "key_type": "server"})
    ).json()

    ing = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key["raw_key"]},
        json={
            "level": "fatal",
            "exception_type": "DatabaseError",
            "message": "Помилка з'єднання з базою даних",
            "environment": "production",
            "release": "2.1.0",
        },
    )
    assert ing.status_code == 202
    iid = ing.json()["issue_id"]
    await client.post(f"/api/v1/issues/{iid}/notes", headers=headers, json={"body": "Перевірено пул з'єднань"})

    # 1. Summary JSON
    s_res = await client.get(f"/api/v1/reports/summary?project_id={proj['id']}&days=7", headers=headers)
    assert s_res.status_code == 200
    s_data = s_res.json()
    assert s_data["project_name"] == "PDF Проєкт"
    assert s_data["kpi"]["total_issues"] == 1
    assert s_data["kpi"]["events_in_period"] == 1
    assert s_data["issues"][0]["notes"][0]["body"] == "Перевірено пул з'єднань"

    # 2. Export PDF (pure PDF, valid magic bytes + SHA-256 header)
    pdf_res = await client.get(f"/api/v1/reports/export-pdf?project_id={proj['id']}&days=7", headers=headers)
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"] == "application/pdf"
    assert pdf_res.content.startswith(b"%PDF-")
    assert len(pdf_res.content) > 1500
    assert len(pdf_res.headers.get("x-report-sha256") or "") == 64
