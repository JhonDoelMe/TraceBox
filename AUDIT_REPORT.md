# TraceBox — Technical Audit Report (`AUDIT_REPORT.md`)

- **Audit Date:** 2026-12-16
- **Baseline Commit:** `2420af22cf00c0e858dc8ceb3048e7a05a7c5346` (`v0.8.1`, branch `main`)
- **Post-Remediation Release:** `v0.8.2`
- **Scope:** Full-stack independent review of Backend (FastAPI/SQLAlchemy/Alembic/Redis), Security, Concurrency & Data Integrity, Performance, Frontend/PWA, all 4 SDKs (Python, Browser JS, Node.js, PHP), and DevOps (Docker, Compose, Nginx, Backup/Restore).

---

## 1. Executive Summary

| Severity | Confirmed Findings | Fixed in `v0.8.2` | Remaining / Accepted Risk |
| :--- | :---: | :---: | :---: |
| **P0 (Critical)** | 3 | **3** | 0 |
| **P1 (High / Prod Blocker)** | 6 | **6** | 0 |
| **P2 (Medium / Reliability & Security)** | 5 | **5** | 0 |
| **P3 (Low / Polish & Maintenance)** | 2 | **1** | 1 (tracked) |
| **Total** | **16** | **15** | **1** |

All three pre-identified findings (`HIGH-01`, `HIGH-02`, `MEDIUM-01`) were independently verified against the source code and **confirmed as real defects**. All three, along with 12 additional confirmed P0/P1/P2/P3 defects discovered during the audit, have been remediated and covered by automated regression tests.

---

## 2. Full Findings Registry

### P0 — Critical Vulnerabilities & Data Integrity Risks

| ID | Title | Evidence (Baseline) | Impact | Status |
| :--- | :--- | :--- | :--- | :--- |
| **HIGH-01** | Unbounded HTTP body read (`request.body()`) & non-streaming decompression | `backend/app/routers/ingest.py:110`, `backend/app/routers/sentry.py:183,224` | OOM DoS in 256 MB container via chunked flood, spoofed `Content-Length`, or decompression bomb before length check runs. | **FIXED** (`services/http_limits.py`) |
| **HIGH-02** | Race condition during first-run admin setup & multi-worker bootstrap | `backend/app/routers/setup.py:48-63`, `backend/app/services/bootstrap.py:26-39` | Parallel requests to `/api/v1/setup/complete` with distinct usernames could create multiple admin accounts; parallel worker startup could crash with `IntegrityError`. | **FIXED** (atomic PK sentinel + `BEGIN IMMEDIATE` / `pg_advisory_xact_lock`) |
| **DEF-04** | Duplicate `event_id` returns HTTP 500 + concurrent `_upsert_issue` session rollback & lost count updates | `backend/app/services/ingest.py:64-95,187-192` | Retrying SDK/Sentry deliveries crashed with unhandled `IntegrityError` (HTTP 500); concurrent same-fingerprint ingest could lose `events_count` increments or roll back attached ORM state. | **FIXED** (idempotent `event_id` dedup, cross-project isolation, SAVEPOINT + SQL atomic increment) |

### P1 — High-Priority Security, Reliability & Production Blockers

| ID | Title | Evidence (Baseline) | Impact | Status |
| :--- | :--- | :--- | :--- | :--- |
| **MEDIUM-01** | SSRF via DNS rebinding (TOCTOU) + IPv4-mapped IPv6/CGNAT bypass + unvalidated Web Push endpoints | `backend/app/services/webhooks.py:29-41,102,125-126`; `backend/app/routers/notifications.py:125` | `validate_webhook_url` resolved DNS separately from `httpx.AsyncClient`; `::ffff:127.0.0.1` / `100.64.0.0/10` / `metadata.google.internal` gaps; authenticated `member` could supply internal HTTPS push URLs. | **FIXED** (`_PinnedIPNetworkBackend`, `is_global` + IPv6 unwrapping, Push endpoint SSRF validation) |
| **DEF-05** | Fire-and-forget webhooks & push tasks without retries, strong task refs, or shutdown drain | `backend/app/services/webhooks.py:125-166`; `backend/app/services/notifications.py:272` | Python GC could cancel weak-ref tasks; transient 5xx/429 dropped webhooks permanently; no `X-TraceBox-Delivery` dedup header; container restarts killed in-flight deliveries. | **FIXED** (3-attempt exponential backoff, `X-TraceBox-Delivery`, tracked task sets, lifespan drain) |
| **DEF-06** | Stored XSS via unvalidated `repo_url` / `public_url` (`javascript:` / `data:` schemes) | `backend/app/schemas.py:324,327`; `routers/legal.py:147`; `routers/public_hub.py:189`; `frontend/js/app.js:139` | `html.escape()` does not neutralize `javascript:` URI schemes in `<a href>`. | **FIXED** (Pydantic scheme validator + server/client `http(s)://` allowlists) |
| **DEF-07** | CSRF & Host header spoofing via untrusted `X-Forwarded-Host` and missing `Referer` fallback | `backend/app/main.py:60-69,122-129`; `backend/app/routers/public_hub.py:126-127` | Untrusted peers could spoof `X-Forwarded-Host` to match `Origin` or poison `/downloads` & `/guides` snippets; cookie mutations without `Origin` skipped `Referer` checks. | **FIXED** (`trusted_proxies`-gated `X-Forwarded-*`, `Origin`/`Referer` enforcement) |
| **DEF-08** | Auth timing side-channel (username enumeration) + 1s post-`logout-all` re-login rejection + incomplete cookie deletion | `backend/app/routers/auth.py:57,115,206,224`; `backend/app/deps.py:73-82` | Unknown users returned ~100x faster than valid users; `tokens_valid_after = now + 1s` broke immediate re-login; `delete_cookie` omitted `httponly`/`samesite`/`secure`. | **FIXED** (dummy bcrypt check, microsecond `iat_us` claim, full cookie delete flags) |
| **DEF-09** | Unbounded RAM report scan, non-atomic Redis rate limiter, missing PG connection pool tuning, Alembic ignoring `instance.config.json` | `backend/app/services/reports.py:85-96`; `services/rate_limiter.py:38-45`; `database.py:33-46`; `alembic/env.py:22-25` | Report generation loaded all raw events into RAM (OOM risk); crash between Redis `INCR` and `EXPIRE` created permanent lockout keys; PG lacked `pool_pre_ping`/`pool_recycle`; Alembic ignored Zero-`.env` DB URL. | **FIXED** (SQL `GROUP BY` reports, Redis Lua atomic `INCR+EXPIRE`, PG pool config + `pool_pre_ping`, Alembic bootstrap config load) |

### P2 — Medium Reliability, SDK, Frontend & DevOps Defects

| ID | Title | Evidence (Baseline) | Impact | Status |
| :--- | :--- | :--- | :--- | :--- |
| **DEF-10** | SDK gaps across Python, Browser JS, Node.js, PHP (retries, `event_id`, flush/drain, handler chaining, TLS options) | `sdk/python/tracebox.py`, `sdk/js/tracebox.js`, `sdk/node/tracebox-node.js`, `sdk/php/tracebox.php` | Browser SDK lacked `event_id` & bounded dedup pruning; Python/Node/PHP lacked retries; Node lacked `flush()`/`close()`; PHP overwrote host error/exception handlers instead of chaining. | **FIXED** across all 4 SDKs (backward-compatible) |
| **DEF-11** | Frontend session state leakage on logout, unescaped sparkline SVG `<title>`, nav listener bug, raw 401 on file download | `frontend/js/app.js:1264,1583,1595,1999,2015` | Revealed API keys and 30s notification polling survived logout in JS memory; clicking `/downloads` triggered `switchTab(undefined)`; expired sessions navigated to raw JSON on PDF/ZIP download. | **FIXED** (`clearSessionState()`, `safeHttpUrl()`, `escapeHtml()`, `[data-tab]` selector, authenticated Blob downloads) |
| **DEF-12** | Container & Proxy hardening (`HEALTHCHECK /health/live`, hardcoded `--forwarded-allow-ips=127.0.0.1`, missing `cap_drop`/`pids_limit`) | `Dockerfile:40,42`; `docker-compose.yml:20-22`; `deploy/nginx.conf.example:36-47` | Docker healthcheck missed broken DB; Docker bridge `172.17.0.1` proxy headers dropped by uvicorn; container kept default Linux capabilities. | **FIXED** (`/health/ready`, configurable `FORWARDED_ALLOW_IPS`, `cap_drop: [ALL]`, `pids_limit: 128`, `tmpfs`) |
| **DEF-13** | Unescaped SQL `LIKE` wildcards (`%`, `_`) in issue search | `backend/app/routers/issues.py:191-192` | Querying `%` matched all issues unpredictably. | **FIXED** (`escape="\\"`) |
| **DEF-14** | Unbounded in-memory notification cooldown & single-process scope | `backend/app/services/notifications.py:36,112-120` | Dict never evicted expired entries and did not coordinate across workers when Redis was active. | **FIXED** (Redis `SET NX EX` + bounded in-memory eviction) |

### P3 — Low / Maintenance

| ID | Title | Evidence (Baseline) | Status |
| :--- | :--- | :--- | :--- |
| **DEF-15** | 11 `fpdf2` `DeprecationWarning` messages (`ln=True`) during PDF export | `backend/app/services/reports.py:237-360` | **FIXED** (migrated to `XPos.LMARGIN`/`YPos.NEXT`; 0 warnings in pytest) |
| **DEF-16** | CSP includes `'unsafe-inline'` for inline theme-boot script and inline styles | `backend/app/main.py:142-143`, `frontend/index.html:15-28` | **OPEN (Tracked)** — Moving inline theme boot script to an external file or per-request nonce is recommended for `v0.9.0`. |

---

## 3. Verification Summary

- **Automated Test Suite (`pytest -v`):** **59 passed, 0 failed, 0 warnings** (44 baseline + 15 new audit hardening tests in `backend/tests/test_v082_audit_hardening.py`).
- **Alembic Migrations:** `alembic upgrade head → downgrade base → upgrade head` across `001`–`007` passed (`exit 0`).
- **SDK Validation:** Python SDK (unit + FastAPI ASGI + retry tests), Node.js SDK (live local HTTP server + 503 retry + dedup + scrubbing + `close()`), Browser JS SDK (VM sandbox + `event_id` + retry + URL scrubbing), JS syntax (`node --check`). PHP runtime unavailable on audit host (`php` binary not installed; statically audited).
- **Controlled Local Benchmark (SQLite WAL on Windows NTFS):** 150 events ingested in 11.41s (p50 73.2 ms, p95 110.7 ms), SQL report aggregation 193.0 ms, WAL backup/restore `PRAGMA integrity_check = ok`, peak Python heap 7.94 MB.
- **Environment Constraints (Disclosed Transparently):** Local Docker Desktop daemon was not running and local PostgreSQL/Redis/PHP runtimes were not installed on this Windows workstation; PostgreSQL pooling, Redis Lua rate limiting, and `pg_advisory_xact_lock` paths were verified via static analysis + unit/mock tests and require live smoke verification on the VPS target.
