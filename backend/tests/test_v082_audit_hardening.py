from __future__ import annotations

import asyncio
import gzip
import json
import subprocess
import sys
import uuid
import zlib
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.database import get_session_factory
from app.models import ApiKey, Event, Issue, Project, ProjectWebhook, User
from app.services.bootstrap import ensure_initial_admin
from app.services.http_limits import read_body_limited
from app.services.rate_limiter import SlidingWindowRateLimiter
from app.services.reports import build_report_data
from app.services.security import encrypt_secret, generate_api_key
from app.services.webhooks import (
    _PinnedIPNetworkBackend,
    send_single_webhook,
    validate_and_resolve_webhook_url,
    validate_webhook_url,
)


# ---------------------------------------------------------------------------
# HIGH-01: Streaming HTTP body size limits & decompression bombs
# ---------------------------------------------------------------------------


class _FakeStreamRequest:
    """Minimal Request stand-in to verify streaming abort & Content-Length spoofing."""

    def __init__(self, chunks: list[bytes], headers: dict[str, str] | None = None) -> None:
        self._chunks = chunks
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.chunks_read = 0

    async def stream(self):
        for ch in self._chunks:
            self.chunks_read += 1
            yield ch


async def test_high01_streaming_aborts_early_and_blocks_spoofed_content_length() -> None:
    # 1. Oversized Content-Length rejected BEFORE reading any chunk
    req_declared = _FakeStreamRequest([b"x" * 100], headers={"content-length": "999999"})
    with pytest.raises(HTTPException) as exc_info:
        await read_body_limited(req_declared, max_bytes=1024)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 413
    assert req_declared.chunks_read == 0

    # 2. Spoofed small Content-Length with 10x 512-byte chunks (> 1024) aborts on chunk #3
    req_spoofed = _FakeStreamRequest(
        [b"a" * 512 for _ in range(10)],
        headers={"content-length": "100"},
    )
    with pytest.raises(HTTPException) as exc_info2:
        await read_body_limited(req_spoofed, max_bytes=1024)  # type: ignore[arg-type]
    assert exc_info2.value.status_code == 413
    assert req_spoofed.chunks_read == 3  # Stopped reading immediately once > 1024 bytes!

    # 3. Chunked gzip decompression bomb aborts incrementally
    bomb = gzip.compress(b"B" * 200_000)
    assert len(bomb) < 4096
    chunks = [bomb[i : i + 64] for i in range(0, len(bomb), 64)]
    req_bomb = _FakeStreamRequest(chunks, headers={"content-encoding": "gzip"})
    with pytest.raises(HTTPException) as exc_info3:
        await read_body_limited(req_bomb, max_bytes=8192, allow_compression=True)  # type: ignore[arg-type]
    assert exc_info3.value.status_code == 413

    # 4. Deflate bomb rejected
    deflate_bomb = zlib.compress(b"C" * 100_000)
    req_def = _FakeStreamRequest([deflate_bomb], headers={"content-encoding": "deflate"})
    with pytest.raises(HTTPException) as exc_info4:
        await read_body_limited(req_def, max_bytes=8192, allow_compression=True)  # type: ignore[arg-type]
    assert exc_info4.value.status_code == 413

    # 5. Stacked/unsupported encodings rejected with 415
    req_stacked = _FakeStreamRequest([b"{}"], headers={"content-encoding": "gzip, gzip"})
    with pytest.raises(HTTPException) as exc_info5:
        await read_body_limited(req_stacked, max_bytes=8192, allow_compression=True)  # type: ignore[arg-type]
    assert exc_info5.value.status_code == 415


async def test_high01_ingest_gzip_valid_and_bomb_and_chunked(
    client: httpx.AsyncClient,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    _project, _key, raw_key = project_with_key

    # Valid gzipped JSON accepted on /api/v1/ingest
    valid_gz = gzip.compress(json.dumps({"message": "gzipped event ok"}).encode("utf-8"))
    ok = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key, "Content-Encoding": "gzip", "Content-Type": "application/json"},
        content=valid_gz,
    )
    assert ok.status_code == 202

    # Gzip bomb rejected with 413 on /api/v1/ingest
    bomb_gz = gzip.compress(b'{"message":"' + (b"Z" * 150_000) + b'"}')
    assert len(bomb_gz) < 8192
    r_bomb = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key, "Content-Encoding": "gzip", "Content-Type": "application/json"},
        content=bomb_gz,
    )
    assert r_bomb.status_code == 413

    # Chunked streaming body exceeding limit rejected with 413
    async def _gen_chunks():
        for _ in range(20):
            yield b"X" * 8192

    r_chunked = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key, "Content-Type": "application/json"},
        content=_gen_chunks(),
    )
    assert r_chunked.status_code == 413


# ---------------------------------------------------------------------------
# HIGH-02: Atomic initial admin initialization under concurrency
# ---------------------------------------------------------------------------


async def test_high02_concurrent_setup_creates_exactly_one_admin(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRACEBOX_INSTANCE_CONFIG", str(tmp_path / "instance.config.json"))

    async def _attempt(idx: int) -> int:
        r = await client.post(
            "/api/v1/setup/complete",
            json={
                "admin_username": f"admin_{idx}",
                "admin_password": f"VeryStrongPass!{idx:04d}",
                "instance_name": "TraceBox",
                "org_name": "Org",
            },
        )
        return r.status_code

    statuses = await asyncio.gather(*[_attempt(i) for i in range(6)])
    assert statuses.count(201) == 1
    assert statuses.count(409) == 5

    total_users = (await db_session.execute(select(func.count(User.id)))).scalar_one()
    assert total_users == 1

    st = await client.get("/api/v1/setup/status")
    assert st.status_code == 200
    assert st.json()["setup_required"] is False


async def test_high02_concurrent_ensure_initial_admin_is_idempotent(
    test_settings: Settings,
) -> None:
    factory = get_session_factory()

    async def _boot_worker():
        async with factory() as sess:
            return await ensure_initial_admin(sess, test_settings)

    results = await asyncio.gather(*[_boot_worker() for _ in range(4)])
    created = [u for u in results if u is not None]
    assert len(created) == 1

    async with factory() as sess:
        total = (await sess.execute(select(func.count(User.id)))).scalar_one()
        assert total == 1


# ---------------------------------------------------------------------------
# MEDIUM-01: SSRF, IPv4-mapped IPv6, DNS rebinding pinning & redirects
# ---------------------------------------------------------------------------


def test_medium01_ssrf_blocks_ipv4_mapped_ipv6_cgnat_and_mixed_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocked_urls = [
        "http://[::ffff:127.0.0.1]/hook",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[::ffff:10.0.0.1]/internal",
        "http://100.64.0.1/cgnat",
        "http://0.0.0.0/zero",
        "http://metadata.google.internal/computeMetadata/v1/",
        "https://sub.localhost/hook",
        "https://example.com/\r\nInjected: 1",
    ]
    for bad in blocked_urls:
        with pytest.raises(ValueError):
            validate_webhook_url(bad, resolve_dns=False)

    # Mixed DNS response containing 1 public IP + 1 private IP MUST be rejected
    def _mixed_dns(*_args: Any, **_kwargs: Any):
        return [
            (2, 1, 6, "", ("93.184.216.34", 443)),
            (2, 1, 6, "", ("10.0.0.5", 443)),
        ]

    monkeypatch.setattr("socket.getaddrinfo", _mixed_dns)
    with pytest.raises(ValueError, match="SSRF"):
        validate_and_resolve_webhook_url("https://dual-dns.example.com/hook", resolve_dns=True)


async def test_medium01_dns_rebinding_pinned_ip_and_redirect_rejection(
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _key, _raw = project_with_key

    # 1. Verify _PinnedIPNetworkBackend always passes pinned_ip to TCP connect (ignoring DNS)
    connected_targets: list[tuple[str, int]] = []

    async def _fake_super_connect(self, host: str, port: int, **_kw: Any):
        connected_targets.append((host, port))
        raise ConnectionRefusedError("stubbed tcp connect")

    monkeypatch.setattr("httpcore.AnyIOBackend.connect_tcp", _fake_super_connect)
    backend = _PinnedIPNetworkBackend(expected_host="rebind.example.com", pinned_ip="93.184.216.34")
    with pytest.raises(ConnectionRefusedError):
        await backend.connect_tcp("rebind.example.com", 443)
    assert connected_targets == [("93.184.216.34", 443)]

    # Mismatched host rejected by backend
    with pytest.raises(ValueError, match="SSRF"):
        await backend.connect_tcp("evil.example.com", 443)

    # 2. Verify send_single_webhook resolves DNS ONCE per attempt, pins IP, and rejects 302 redirects
    dns_calls = 0

    def _rebinding_dns(host: str, port: int, **_kw: Any):
        nonlocal dns_calls
        dns_calls += 1
        if dns_calls == 1:
            return [(2, 1, 6, "", ("93.184.216.34", port))]
        # Second lookup would rebind to loopback
        return [(2, 1, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr("socket.getaddrinfo", _rebinding_dns)
    pinned_calls: list[tuple[str, str]] = []

    def _mock_transport(expected_host: str, pinned_ip: str):
        pinned_calls.append((expected_host, pinned_ip))

        def _handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8090/internal"})

        return httpx.MockTransport(_handler)

    monkeypatch.setattr("app.services.webhooks._build_pinned_transport", _mock_transport)

    hook = ProjectWebhook(
        project_id=project.id,
        name="RebindTest",
        url="https://rebind.example.com/hook",
        secret_encrypted=encrypt_secret("whsec_test", test_settings.secret_key),
        events_csv="new_issue",
        is_active=True,
    )
    db_session.add(hook)
    await db_session.commit()

    ok, code, err = await send_single_webhook(
        db_session, hook, event_type="new_issue", payload={"event": "new_issue"}, backoff_base=0.0
    )
    assert ok is False
    assert code == 302
    assert err is not None and "redirects disabled" in err
    # Exactly 1 DNS call, pinned to verified public IP, NOT retried on 302
    assert dns_calls == 1
    assert pinned_calls == [("rebind.example.com", "93.184.216.34")]


async def test_medium01_push_subscribe_blocks_ssrf_endpoints(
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

    for bad_ep in (
        "https://127.0.0.1:8090/internal",
        "https://169.254.169.254/latest/meta-data/",
        "http://fcm.googleapis.com/fcm/send/demo",
    ):
        r = await client.post(
            "/api/v1/notifications/subscribe",
            headers=headers,
            json={"endpoint": bad_ep, "keys": {"p256dh": "B" * 40, "auth": "A" * 20}},
        )
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# DEF-04 & DEF-05: Event idempotency, concurrent ingest, webhook retry/backoff
# ---------------------------------------------------------------------------


async def test_def04_duplicate_event_id_idempotent_and_cross_project_isolated(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    proj1, _k1, raw_key1 = project_with_key
    ev_id = str(uuid.uuid4())
    payload = {"event_id": ev_id, "exception_type": "RetryError", "message": "transient boom"}

    r1 = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key1}, json=payload)
    assert r1.status_code == 202
    assert r1.json()["status"] == "accepted"

    # Retried delivery with identical event_id returns 202 idempotently (NO 500, NO count inflation)
    r2 = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key1}, json=payload)
    assert r2.status_code == 202
    assert r2.json()["status"] == "duplicate"
    assert r2.json()["issue_id"] == r1.json()["issue_id"]
    assert r2.json()["event_id"] == ev_id

    issue = (await db_session.execute(select(Issue).where(Issue.id == r1.json()["issue_id"]))).scalar_one()
    assert issue.events_count == 1
    ev_cnt = (await db_session.execute(select(func.count(Event.id)).where(Event.issue_id == issue.id))).scalar_one()
    assert ev_cnt == 1

    # Second project reusing the same event_id does NOT see Project 1's issue_id
    proj2 = Project(slug="other-proj", name="Other", platform="python", retention_days=30)
    db_session.add(proj2)
    await db_session.flush()
    raw_key2, prefix2, hash2 = generate_api_key()
    db_session.add(
        ApiKey(
            project_id=proj2.id,
            label="k2",
            key_prefix=prefix2,
            key_hash=hash2,
            key_type="server",
            rate_limit_rpm=100,
            is_active=True,
        )
    )
    await db_session.commit()

    r_other = await client.post("/api/v1/ingest", headers={"X-API-Key": raw_key2}, json=payload)
    assert r_other.status_code == 202
    assert r_other.json()["issue_id"] != r1.json()["issue_id"]
    assert r_other.json()["event_id"] != ev_id


async def test_def04_concurrent_same_fingerprint_ingest_keeps_exact_count(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
) -> None:
    project, api_key, raw_key = project_with_key
    api_key.rate_limit_rpm = 100
    await db_session.commit()

    async def _send_one(i: int) -> httpx.Response:
        return await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": raw_key},
            json={
                "exception_type": "RaceError",
                "message": f"concurrent failure {i}",
                "stacktrace": [{"filename": "app/worker.py", "function": "run", "lineno": 12, "in_app": True}],
            },
        )

    resps = await asyncio.gather(*[_send_one(i) for i in range(8)])
    assert all(r.status_code == 202 for r in resps)
    issue_ids = {r.json()["issue_id"] for r in resps}
    assert len(issue_ids) == 1

    issue_id = next(iter(issue_ids))
    issue = (await db_session.execute(select(Issue).where(Issue.id == issue_id))).scalar_one()
    stored = (await db_session.execute(select(func.count(Event.id)).where(Event.issue_id == issue_id))).scalar_one()
    assert issue.events_count == 8
    assert stored == 8


async def test_def05_webhook_retries_5xx_with_stable_delivery_id_and_skips_4xx(
    db_session: AsyncSession,
    project_with_key: tuple[Project, ApiKey, str],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _key, _raw = project_with_key
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, **_kw: [(2, 1, 6, "", ("93.184.216.34", port))],
    )

    seen_deliveries: list[str] = []
    responses = iter([503, 502, 200])

    def _retry_transport(_expected_host: str, _pinned_ip: str):
        def _handler(req: httpx.Request) -> httpx.Response:
            seen_deliveries.append(req.headers.get("x-tracebox-delivery", ""))
            return httpx.Response(next(responses))

        return httpx.MockTransport(_handler)

    monkeypatch.setattr("app.services.webhooks._build_pinned_transport", _retry_transport)

    hook = ProjectWebhook(
        project_id=project.id,
        name="RetryHook",
        url="https://hooks.example.com/cb",
        secret_encrypted=encrypt_secret("whsec_retry", test_settings.secret_key),
        events_csv="new_issue",
        is_active=True,
    )
    db_session.add(hook)
    await db_session.commit()

    ok, code, err = await send_single_webhook(
        db_session,
        hook,
        event_type="new_issue",
        payload={"event": "new_issue"},
        max_attempts=3,
        backoff_base=0.0,
    )
    assert ok is True
    assert code == 200
    assert err is None
    assert len(seen_deliveries) == 3
    assert len(set(seen_deliveries)) == 1 and seen_deliveries[0] != ""

    # 400 Bad Request is NOT retried
    bad_calls = 0

    def _bad_transport(_expected_host: str, _pinned_ip: str):
        def _handler(_req: httpx.Request) -> httpx.Response:
            nonlocal bad_calls
            bad_calls += 1
            return httpx.Response(400)

        return httpx.MockTransport(_handler)

    monkeypatch.setattr("app.services.webhooks._build_pinned_transport", _bad_transport)
    ok2, code2, _ = await send_single_webhook(
        db_session, hook, event_type="new_issue", payload={"event": "new_issue"}, max_attempts=3, backoff_base=0.0
    )
    assert ok2 is False
    assert code2 == 400
    assert bad_calls == 1


# ---------------------------------------------------------------------------
# DEF-06, DEF-07, DEF-08, DEF-09: XSS URLs, CSRF Referer, Auth re-login, LIKE escape, Reports SQL
# ---------------------------------------------------------------------------


async def test_def06_def07_def08_def09_security_and_query_hardening(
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
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # DEF-06: javascript: and data: URLs rejected in settings
    bad_repo = await client.put(
        "/api/v1/settings",
        headers=headers,
        json={"repo_url": "javascript:alert(1)"},
    )
    assert bad_repo.status_code == 422

    bad_pub = await client.put(
        "/api/v1/settings",
        headers=headers,
        json={"public_url": "data:text/html,<script>alert(1)</script>"},
    )
    assert bad_pub.status_code == 422

    # DEF-07: CSRF Referer fallback blocks cross-origin cookie mutation even without Origin header
    client.cookies.set("tracebox_session", token)
    csrf_ref = await client.post(
        "/api/v1/projects",
        headers={"Referer": "https://attacker.example/csrf.html"},
        json={"name": "Bad", "slug": "bad-proj"},
    )
    assert csrf_ref.status_code == 403
    client.cookies.clear()

    # DEF-08: logout-all invalidates old token, and immediate same-second re-login works cleanly
    lo = await client.post("/api/v1/auth/logout-all", headers=headers)
    assert lo.status_code == 204
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401

    login2 = await client.post(
        "/api/v1/auth/login",
        json={"username": test_settings.admin_username, "password": test_settings.admin_password},
    )
    assert login2.status_code == 200
    headers2 = {"Authorization": f"Bearer {login2.json()['access_token']}"}
    assert (await client.get("/api/v1/auth/me", headers=headers2)).status_code == 200

    # DEF-09: LIKE wildcard escaping & SQL-aggregated reports
    project, _k, raw_key = project_with_key
    await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": raw_key},
        json={"exception_type": "ValueError", "message": "normal error message", "release": "1.2.3"},
    )
    # Searching literal '%' must NOT match "normal error message"
    q_pct = await client.get("/api/v1/issues?q=%25", headers=headers2)
    assert q_pct.status_code == 200
    assert q_pct.json()["total"] == 0

    rep = await build_report_data(db_session, project_id=project.id, days=7)
    assert rep["kpi"]["events_in_period"] == 1
    assert rep["by_level"]["error"] == 1
    assert rep["by_release"]["1.2.3"] == 1
    assert rep["issues"][0]["events_period"] == 1


async def test_def09_atomic_redis_rate_limiter_lua_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int, str, int]] = []

    class _FakeRedis:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}

        async def eval(self, script: str, numkeys: int, key: str, ttl: int):
            calls.append((script, numkeys, key, ttl))
            self.counts[key] = self.counts.get(key, 0) + 1
            return [self.counts[key], ttl]

    fake = _FakeRedis()
    monkeypatch.setattr("app.services.rate_limiter.get_redis", lambda: fake)
    rl = SlidingWindowRateLimiter()
    assert (await rl.allow_async(42, 2)) == (True, 0)
    assert (await rl.allow_async(42, 2)) == (True, 0)
    allowed, retry_after = await rl.allow_async(42, 2)
    assert allowed is False
    assert retry_after >= 1
    assert len(calls) == 3


# ---------------------------------------------------------------------------
# DEF-10: SDK Reliability (Python retry/close + Node.js runtime smoke test)
# ---------------------------------------------------------------------------


def test_def10_python_sdk_retries_transient_503_with_same_event_id(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error

    sdk_dir = Path(__file__).resolve().parents[2] / "sdk" / "python"
    if str(sdk_dir) not in sys.path:
        sys.path.insert(0, str(sdk_dir))
    import tracebox as sdk

    seen_ids: list[str] = []

    class _OkResp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self, _n: int = 64) -> bytes:
            return b'{"status":"accepted"}'

    def _fake_urlopen(req, timeout=3.0):
        body = json.loads(req.data.decode("utf-8"))
        seen_ids.append(body["event_id"])
        if len(seen_ids) == 1:
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)
        return _OkResp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    sdk.init(
        url="https://tracebox.example.com",
        api_key="tbx_test_retry_key",
        max_retries=2,
        retry_backoff=0.0,
    )
    ev_id = sdk.capture_message("retry me password=SuperSecret99", level="error")
    sdk.close(timeout=2.0)

    assert ev_id is not None
    assert len(seen_ids) == 2
    assert seen_ids[0] == seen_ids[1] == ev_id


def test_def10_node_sdk_runtime_scrubbing_dedup_and_flush() -> None:
    node_sdk = (Path(__file__).resolve().parents[2] / "sdk" / "node" / "tracebox-node.js").as_posix()
    script = f"""
const http = require("http");
const tb = require({json.dumps(node_sdk)});
const received = [];
let attempts = 0;
const srv = http.createServer((req, res) => {{
  let data = "";
  req.on("data", (c) => data += c);
  req.on("end", () => {{
    attempts++;
    if (attempts === 1) {{ res.writeHead(503); res.end("retry"); return; }}
    received.push(JSON.parse(data));
    res.writeHead(202, {{"Content-Type": "application/json"}});
    res.end('{{"status":"accepted"}}');
  }});
}});
srv.listen(0, "127.0.0.1", async () => {{
  const port = srv.address().port;
  tb.init({{
    url: `http://127.0.0.1:${{port}}`,
    apiKey: "tbx_node_test_key_1234567890",
    environment: "test",
    release: "1.0.0",
    maxRetries: 2,
    retryBackoffMs: 10,
    dedupWindowMs: 5000,
  }});
  const id1 = tb.captureException(new Error("boom with Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdef123456"));
  const idDup = tb.captureException(new Error("boom with Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdef123456"));
  const flushed = await tb.close(3000);
  srv.close();
  console.log(JSON.stringify({{ id1, idDup, flushed, attempts, received }}));
}});
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip())
    assert out["id1"] is not None
    assert out["idDup"] is None  # Deduped within window
    assert out["flushed"] is True
    assert out["attempts"] == 2  # Retried 503 once
    assert len(out["received"]) == 1
    assert out["received"][0]["event_id"] == out["id1"]
    assert "eyJhbGciOiJIUzI1NiJ9" not in out["received"][0]["message"]
    assert "[REDACTED]" in out["received"][0]["message"]


def test_def10_browser_js_sdk_event_id_scrubbing_and_retry() -> None:
    js_sdk = (Path(__file__).resolve().parents[2] / "sdk" / "js" / "tracebox.js").as_posix()
    script = f"""
const fs = require("fs");
const vm = require("vm");
const calls = [];
const listeners = {{}};
const sandbox = {{
  crypto: require("crypto").webcrypto,
  console,
  setTimeout,
  clearTimeout,
  AbortController,
  Date,
  Map,
  Math,
  JSON,
  Array,
  Object,
  String,
  Number,
  Error,
  RegExp,
  Uint8Array,
  location: {{ origin: "https://app.example.com", href: "https://app.example.com/page?token=secret123" }},
  navigator: {{ userAgent: "NodeTest/1.0" }},
  innerWidth: 1280,
  innerHeight: 720,
  addEventListener: (ev, fn) => {{ listeners[ev] = fn; }},
  fetch: (url, opts) => {{
    calls.push({{ url, body: JSON.parse(opts.body) }});
    if (calls.length === 1) return Promise.resolve({{ status: 503 }});
    return Promise.resolve({{ status: 202 }});
  }},
}};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(js_sdk)}, "utf8"), sandbox);
sandbox.TraceBox.init({{
  url: "https://tracebox.example.com",
  apiKey: "tbx_browser_test_key_123456",
  environment: "production",
  release: "2.0.0",
  maxRetries: 1,
}});
const id = sandbox.TraceBox.captureException(new Error("fail postgres://u:MyPass@db:5432/app"));
setTimeout(() => {{
  console.log(JSON.stringify({{ id, calls }}));
}}, 650);
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip())
    assert out["id"] is not None and len(out["id"]) == 36
    assert len(out["calls"]) == 2
    assert out["calls"][0]["body"]["event_id"] == out["id"]
    assert out["calls"][1]["body"]["event_id"] == out["id"]
    assert "MyPass" not in out["calls"][0]["body"]["message"]
    assert "secret123" not in out["calls"][0]["body"]["request"]["url"]

