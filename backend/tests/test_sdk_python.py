from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.schemas import IngestEventRequest

SDK_PYTHON_DIR = Path(__file__).resolve().parents[2] / "sdk" / "python"
if str(SDK_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(SDK_PYTHON_DIR))

import tracebox  # noqa: E402


def test_python_sdk_captures_valid_ingest_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []

    tracebox.init(
        url="https://tracebox.example.com",
        api_key="tbx_test_key_1234567890",
        environment="staging",
        release="1.0.0",
    )
    assert tracebox._client is not None
    monkeypatch.setattr(tracebox._client, "_send", lambda payload: sent.append(payload))

    try:
        raise ValueError("Tank overflow: 75L")
    except ValueError as exc:
        event_id = tracebox.capture_exception(exc, tags={"component": "fuel"})

    tracebox.flush(timeout=2.0)
    assert event_id is not None
    assert len(sent) == 1

    # Validate payload directly against server IngestEventRequest schema
    validated = IngestEventRequest.model_validate(sent[0])
    assert validated.exception_type == "ValueError"
    assert validated.environment == "staging"
    assert validated.release == "1.0.0"
    assert validated.stacktrace and len(validated.stacktrace) >= 1
    assert validated.stacktrace[-1].in_app is True


async def test_python_sdk_fastapi_middleware_captures_and_redacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict[str, Any]] = []
    tracebox.init(url="https://tracebox.example.com", api_key="tbx_test_key_1234567890")
    assert tracebox._client is not None
    monkeypatch.setattr(tracebox._client, "_send", lambda payload: sent.append(payload))

    demo = FastAPI()
    tracebox.install_fastapi(demo)

    @demo.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError("Simulated crash")

    transport = httpx.ASGITransport(app=demo, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://demo") as ac:
        resp = await ac.get(
            "/boom?id=42",
            headers={"Authorization": "Bearer secret-jwt", "X-Custom": "ok"},
        )
    assert resp.status_code == 500
    tracebox.flush(timeout=2.0)

    assert len(sent) == 1
    req = sent[0]["request"]
    assert req["path"] == "/boom"
    assert req["query_string"] == "id=42"
    assert req["headers"]["authorization"] == "[REDACTED]"
    assert req["headers"]["x-custom"] == "ok"


def test_python_sdk_noop_when_uninitialized() -> None:
    tracebox.init(url="", api_key="")
    assert tracebox.capture_message("ignored") is None
