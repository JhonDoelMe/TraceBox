# TraceBox — Fixes & Regression Test Report (`FIXES_REPORT.md`)

- **Baseline Commit:** `2420af22cf00c0e858dc8ceb3048e7a05a7c5346` (`v0.8.1`)
- **Target Version:** `v0.8.2`
- **Date:** 2026-12-16

---

## 1. Summary of Code Changes

| File | Finding(s) | Technical Change |
| :--- | :--- | :--- |
| `backend/app/services/http_limits.py` *(new)* | **HIGH-01 (P0)** | Implemented `read_body_limited()` with `Content-Length` pre-check, strict async chunk streaming abort, rejection of stacked/unsupported `Content-Encoding`, and bounded incremental `zlib.decompressobj` decompression. |
| `backend/app/routers/ingest.py` | **HIGH-01 (P0)** | Replaced `await request.body()` with `await read_body_limited(request, max_body, allow_compression=True)` and added `UnicodeDecodeError` handling. |
| `backend/app/routers/sentry.py` | **HIGH-01 (P0)** | Replaced `await request.body()` + post-read `_decompress_safely()` with streaming `read_body_limited()` on both `/envelope` and `/store`. |
| `backend/app/services/bootstrap.py` | **HIGH-02 (P0)** | Added `is_instance_initialized()` and `create_initial_admin_atomic()` using DB primary-key sentinel `_initial_admin_initialized` inside `instance_settings`, `BEGIN IMMEDIATE` (SQLite) / `pg_advisory_xact_lock` (PostgreSQL), password hashing outside DB locks, and safe `IntegrityError`/`OperationalError` handling. |
| `backend/app/routers/setup.py` | **HIGH-02 (P0)** | Switched `/api/v1/setup/status` and `/api/v1/setup/complete` to atomic `is_instance_initialized()` and `create_initial_admin_atomic()`, guaranteeing single-admin creation and permanent `409` lockout. |
| `backend/app/services/ingest.py` | **DEF-04 (P0)** | Added idempotent `event_id` deduplication (returns `status="duplicate"` without incrementing `events_count` or raising HTTP 500), cross-project `event_id` isolation, `async with db.begin_nested()` SAVEPOINTs around `Issue` and `Event` inserts, SQL-level atomic `Issue.events_count + 1`, and isolated post-commit notification error handling. |
| `backend/app/services/webhooks.py` | **MEDIUM-01 (P1), DEF-05 (P1)** | Added `validate_and_resolve_webhook_url()` blocking non-global IPs, CGNAT, IPv4-mapped IPv6/6to4/Teredo, and mixed public+private DNS answers; added `_PinnedIPNetworkBackend` (`httpcore.AnyIOBackend`) to pin TCP connections to the verified IP while preserving TLS SNI/hostname verification; added 3-attempt exponential backoff for 5xx/429/network errors, stable `X-TraceBox-Delivery` header, strong-referenced `_pending_tasks`, and `drain_webhook_tasks()`. |
| `backend/app/routers/notifications.py` | **MEDIUM-01 (P1)** | Enforced `validate_webhook_url(..., resolve_dns=False, https_only=True)` on `POST /api/v1/notifications/subscribe` to block internal/private push endpoints. |
| `backend/app/services/notifications.py` | **MEDIUM-01 (P1), DEF-05 (P1), DEF-14 (P2)** | Added SSRF validation before `pywebpush`, `timeout=5`, Redis atomic `SET NX EX` cooldown with bounded in-memory eviction, strong-referenced `_pending_push_tasks`, and `drain_notification_tasks()`. |
| `backend/app/schemas.py` | **DEF-06 (P1)** | Added strict `http://`/`https://` URL validation for `public_url` & `repo_url` and email format validation for `contact_email` on settings and setup requests. |
| `backend/app/routers/legal.py` | **DEF-06 (P1)** | Added defensive `http`/`https` scheme validation before rendering `repo_url` links. |
| `backend/app/routers/public_hub.py` | **DEF-06 (P1), DEF-07 (P1)** | Added `_safe_http_href()` and gated `X-Forwarded-Host` / `X-Forwarded-Proto` in `_resolve_base_url()` behind `is_trusted_proxy()`. |
| `backend/app/main.py` | **DEF-05 (P1), DEF-07 (P1)** | Gated `X-Forwarded-Host` in `_origin_matches_host()` behind `is_trusted_proxy()`, added `Referer` fallback when `Origin` is absent on cookie mutations, and wired `drain_webhook_tasks()` + `drain_notification_tasks()` into lifespan shutdown. |
| `backend/app/services/security.py`, `backend/app/deps.py`, `backend/app/routers/auth.py` | **DEF-08 (P1)** | Added `verify_password_dummy()` for constant-time unknown-user login rejection, added microsecond `iat_us` JWT claim so immediate re-login after `logout-all` succeeds cleanly, exported `is_trusted_proxy()`, and aligned `delete_cookie` security flags (`httponly`, `samesite`, `secure`). |
| `backend/app/database.py` | **DEF-09 (P1)** | Enabled `pool_pre_ping=True` globally and PostgreSQL production pool tuning (`pool_size=10`, `max_overflow=20`, `pool_recycle=1800`, `pool_timeout=30`). |
| `backend/alembic/env.py` | **DEF-09 (P1)** | Called `settings.apply_bootstrap_config(auto_generate_secret=False)` so Zero-`.env` `instance.config.json` DB URLs are respected by Alembic. |
| `backend/app/services/rate_limiter.py` | **DEF-09 (P1)** | Replaced non-atomic Redis `INCR`+`EXPIRE` with an atomic Lua script preventing immortal TTL=-1 keys; added stale-bucket pruning for in-memory fallback. |
| `backend/app/services/reports.py` | **DEF-09 (P1), DEF-15 (P3)** | Replaced full-table Python event scan with SQL `GROUP BY` aggregations (O(1) RAM) and replaced deprecated `ln=True` with `XPos.LMARGIN`/`YPos.NEXT` (0 warnings). |
| `backend/app/routers/issues.py` | **DEF-13 (P2)** | Escaped SQL `LIKE` wildcards (`\`, `%`, `_`) in `q` search filter. |
| `backend/app/routers/health.py` | **DEF-12 (P2)** | Exposed non-fatal `redis` status alongside DB connectivity in `GET /health/ready`. |
| `sdk/python/tracebox.py` | **DEF-10 (P2)** | Added bounded retry/backoff on 429/5xx/network errors (preserving `event_id`), `atexit` shutdown flush, graceful queue drain in `close()`, previous-client cleanup on re-`init()`, inline KV scrubbing, and UA `0.8.2`. |
| `sdk/js/tracebox.js` | **DEF-10 (P2)** | Added UUIDv4 `event_id` generation + return value, bounded `dedupCache` pruning, `AbortController` timeout + 5xx retry, PEM/URL-credential scrubbing. |
| `sdk/node/tracebox-node.js` | **DEF-10 (P2)** | Added in-flight request tracking, `flush()`/`close()`, 5xx/429/network retry (preserving `event_id`), bounded dedup window, and UA `0.8.2`. |
| `sdk/php/tracebox.php` | **DEF-10 (P2)** | Added chaining of prior exception/error handlers, explicit TLS verification & redirect disabling on cURL/stream transports, 5xx/network retry, and UA `0.8.2`. |
| `frontend/js/app.js`, `frontend/index.html`, `frontend/sw.js` | **DEF-11 (P2)** | Added `safeHttpUrl()`, `clearSessionState()` on logout/login/setup (clears revealed keys + polling timer), escaped sparkline `<title>`, fixed `[data-tab]` click listener, switched PDF/ZIP downloads to authenticated `fetch` + Blob, synced version to `v0.8.2`. |
| `Dockerfile`, `docker-compose.yml`, `deploy/nginx.conf.example`, `backend/app/config.py` | **DEF-12 (P2)** | Switched Docker `HEALTHCHECK` to `/health/ready`, added configurable `FORWARDED_ALLOW_IPS`, added `cap_drop: [ALL]`, `pids_limit: 128`, `tmpfs`, added `X-Forwarded-Host` and `client_body_timeout` to Nginx template, bumped version to `0.8.2`. |

---

## 2. New Regression Tests Added

Created `backend/tests/test_v082_audit_hardening.py` with **15 automated tests**:

1. `test_high01_streaming_aborts_early_and_blocks_spoofed_content_length`
2. `test_high01_ingest_gzip_valid_and_bomb_and_chunked`
3. `test_high02_concurrent_setup_creates_exactly_one_admin`
4. `test_high02_concurrent_ensure_initial_admin_is_idempotent`
5. `test_medium01_ssrf_blocks_ipv4_mapped_ipv6_cgnat_and_mixed_dns`
6. `test_medium01_dns_rebinding_pinned_ip_and_redirect_rejection`
7. `test_medium01_push_subscribe_blocks_ssrf_endpoints`
8. `test_def04_duplicate_event_id_idempotent_and_cross_project_isolated`
9. `test_def04_concurrent_same_fingerprint_ingest_keeps_exact_count`
10. `test_def05_webhook_retries_5xx_with_stable_delivery_id_and_skips_4xx`
11. `test_def06_def07_def08_def09_security_and_query_hardening`
12. `test_def09_atomic_redis_rate_limiter_lua_and_fallback`
13. `test_def10_python_sdk_retries_transient_503_with_same_event_id`
14. `test_def10_node_sdk_runtime_scrubbing_dedup_and_flush`
15. `test_def10_browser_js_sdk_event_id_scrubbing_and_retry`

**Total Test Result:** `59 passed, 0 failed, 0 warnings` (`pytest -v`).
