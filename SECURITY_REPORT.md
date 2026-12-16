# TraceBox — Security Report (`SECURITY_REPORT.md`)

- **Version:** `v0.8.2`
- **Date:** 2026-12-16
- **Scope:** Application security, authentication/session lifecycle, multi-project isolation, ingest hardening, outbound network controls, secret sanitization, and deployment boundary.

---

## 1. Threat Model

### Assets Protected
1. **Master Instance Secret (`SECRET_KEY`):** Signs HS256 session JWTs and derives Fernet keys for encrypted 48h API key previews, webhook signing secrets, and Web Push VAPID private keys.
2. **Project Ingest API Keys (`tbx_*`):** Authorize event ingestion (`server` and `browser` keys) and Sentry DSN authentication.
3. **Telemetry Payloads:** Error messages, stack traces, HTTP request headers/URLs, breadcrumbs, and user context that may accidentally contain customer PII or live credentials.
4. **Administrative Control Plane:** User management, instance settings, backup downloads, webhook configuration, and audit logs.
5. **Host / Internal Network:** Loopback services (`127.0.0.1`), Docker bridge networks (`172.17.0.0/16`), RFC1918 subnets, and cloud instance metadata endpoints (`169.254.169.254`, `metadata.google.internal`).

### Trust Boundaries & Threat Actors
- **Unauthenticated Internet Client:** Can reach `/`, `/health/*`, `/downloads`, `/guides`, `/sdk/tracebox.js`, `/license`, `/privacy`, `/terms`, `/api/v1/public-config`, `/api/v1/setup/*`, `/api/v1/auth/login`.
- **Browser Key Holder (Semi-Trusted):** Holds a public-facing `browser` API key (`tbx_*`) embedded in client JavaScript; may attempt payload flooding, decompression bombs, origin spoofing, or cross-project `event_id` probing.
- **Authenticated `member` User:** Can view issues, update issue status, add/delete own notes, export PDF reports, and register Web Push subscriptions; must NOT escalate to admin, read/modify API keys, manage webhooks, or trigger SSRF via push endpoints.
- **Compromised Webhook Target / Malicious DNS Server:** May return `302` redirects to internal IPs or attempt TTL=0 DNS rebinding to pivot into internal services.

---

## 2. Verified Security Controls

| Domain | Control Implemented | Verification Evidence |
| :--- | :--- | :--- |
| **Ingest DoS & Zip-Bomb Defense** | `read_body_limited()` enforces `Content-Length` pre-check, strict chunked streaming abort, single-encoding enforcement (rejects stacked `gzip, gzip` with `415`), and bounded incremental `zlib.decompressobj` decompression on `/api/v1/ingest`, `/api/{id}/envelope`, and `/api/{id}/store`. | `test_high01_streaming_aborts_early_and_blocks_spoofed_content_length`, `test_high01_ingest_gzip_valid_and_bomb_and_chunked` |
| **First-Run Initialization Lockout** | Atomic `create_initial_admin_atomic()` writes primary-key sentinel `_initial_admin_initialized` + first `User` in one serialized transaction (`BEGIN IMMEDIATE` on SQLite, `pg_advisory_xact_lock` on PostgreSQL). Public `/api/v1/setup/complete` permanently returns `409` afterwards. | `test_high02_concurrent_setup_creates_exactly_one_admin`, `test_setup_wizard_first_run_and_lockout_after_completion` |
| **Authentication & Brute-Force Guard** | `bcrypt` (12 rounds), constant-time dummy verification for non-existent usernames, dual-key persistent DB lockout (`ip+username`: 10 attempts, `account`: 20 attempts / 15-min lockout), `HttpOnly` + `SameSite=Lax` + `Secure` (in prod) cookie. | `test_dual_key_login_lockout_and_security_headers_and_csrf`, `routers/auth.py` |
| **JWT Session Revocation** | Individual logout revokes `jti` in DB + optional Redis; password change rotates `pwd_sig`; `POST /api/v1/auth/logout-all` sets microsecond-precise `tokens_valid_after` checked against `iat_us` so prior tokens fail immediately while fresh logins work cleanly. | `test_logout_revokes_jwt_on_server`, `test_rich_profile_logout_all_and_sanitizer_tester`, `test_def06_def07_def08_def09_security_and_query_hardening` |
| **RBAC & Project Isolation** | `require_admin` protects users, API keys, webhooks, settings, maintenance, backups, and audit logs; Sentry ingest binds `api_key.project_id == project_id`; cross-project `event_id` collisions cannot leak or block another project's issues. | `test_auth_login_me_change_password_and_user_roles`, `test_sentry_store_query_key_cross_project_and_zip_bomb`, `test_def04_duplicate_event_id_idempotent_and_cross_project_isolated` |
| **SSRF & DNS Rebinding Protection** | `validate_and_resolve_webhook_url()` rejects non-global IPs (`not ip.is_global`), private/loopback/link-local/CGNAT/reserved ranges, IPv4-mapped IPv6 (`::ffff:*`), 6to4/Teredo, `.local`/`.internal`/metadata hosts, and mixed public+private DNS answers. `_PinnedIPNetworkBackend` pins TCP sockets to the verified IP while preserving TLS SNI & cert verification. `follow_redirects=False` blocks 3xx pivots. Web Push endpoints also validated. | `test_webhook_ssrf_guard_blocks_internal_and_metadata_targets`, `test_medium01_ssrf_blocks_ipv4_mapped_ipv6_cgnat_and_mixed_dns`, `test_medium01_dns_rebinding_pinned_ip_and_redirect_rejection`, `test_medium01_push_subscribe_blocks_ssrf_endpoints` |
| **CSRF & Reverse Proxy Hygiene** | Cookie-authenticated mutations verify `Origin` (or `Referer` fallback) against request host; `X-Forwarded-Host`/`X-Forwarded-Proto`/`X-Forwarded-For` are honored ONLY when peer IP matches `TRUSTED_PROXIES`. | `test_dual_key_login_lockout_and_security_headers_and_csrf`, `test_def06_def07_def08_def09_security_and_query_hardening` |
| **XSS Prevention** | Dynamic HTML uses `escapeHtml()` / `html.escape()`; `public_url` and `repo_url` strictly require `http://` or `https://` at schema, backend render, and frontend render layers; SVG sparkline `<title>` escaped. | `test_def06_def07_def08_def09_security_and_query_hardening` |
| **Zero-Leak Secret Scrubbing** | Dual-layer scrubbing (all 4 client SDKs + server `services/sanitizer.py`) masks passwords, JWT, Bearer/Basic, URL credentials, query tokens, PEM private keys, Telegram/Google/AWS/GitHub/GitLab/Stripe/OpenAI/Slack tokens, `tbx_*` keys, Luhn cards, and admin custom patterns before DB persistence. | `test_sanitizer.py`, `test_zero_leak_sanitizer_deep_patterns`, `test_def10_*` |
| **API Key Lifecycle** | SHA-256 hash stored for auth; encrypted 48h preview (`Fernet`) automatically scrubbed on expiry, manual lock, or revocation; key creation/reveal responses enforce `Cache-Control: no-store`. | `test_api_key_48h_reveal_lock_and_expiry`, `test_user_management_system_status_backup_audit_and_reveal_nostore` |
| **SQL Injection** | 100% parameterized SQLAlchemy ORM/Core queries; search `ILIKE` escapes `%`, `_`, and `\` wildcards. | `test_def06_def07_def08_def09_security_and_query_hardening` |
| **Static Downloads Allowlist** | `/downloads/file/{file_id}` maps strictly from a static dictionary (no user path joining / traversal). | `test_public_downloads_guides_and_sdk_allowlist` |

---

## 3. Residual Risks & Recommended Mitigations

1. **CSP `'unsafe-inline'` (`P3`, Accepted for `v0.8.2`):**
   - `Content-Security-Policy` currently includes `'unsafe-inline'` for `script-src` and `style-src` due to the small inline theme pre-paint script in `frontend/index.html` and server-rendered `/downloads`/`/guides` inline copy helpers.
   - *Mitigation:* All dynamic values are escaped and URL schemes validated. Migrate inline scripts to external static files or per-request nonces in `v0.9.0`.
2. **Web Push (`pywebpush`) Underlying `requests` DNS Lookup:**
   - Web Push endpoints are validated via `validate_webhook_url(..., resolve_dns=True, https_only=True)` before `pywebpush.webpush()` is called, blocking localhost/private/metadata targets and non-HTTPS endpoints. However, `pywebpush` internally uses `requests` which performs its own DNS lookup (meaning a theoretical TTL=0 DNS rebinding window still exists on `pywebpush` specifically, though push endpoints are HTTPS-only with strict TLS cert validation).
   - *Mitigation:* Optionally restrict Web Push endpoints to an allowlist of known browser push services (`fcm.googleapis.com`, `updates.push.services.mozilla.com`, `web.push.apple.com`, `*.notify.windows.com`) in a future release.
3. **Browser Ingest CORS Reflection When `allowed_origins` Is Empty:**
   - If an admin creates a `browser` key without filling `Allowed Origins`, ingest reflects the request `Origin` header for usability.
   - *Mitigation:* Always configure `Allowed Origins` on every `browser` API key in production (documented in UI, `/guides`, and `PRODUCTION_READINESS.md`).
4. **Master Key Rotation:**
   - Changing `SECRET_KEY` immediately invalidates all active sessions, encrypted 48h API key previews, encrypted webhook secrets, and encrypted VAPID private keys (VAPID keys auto-regenerate, requiring browser re-subscription).
   - *Mitigation:* Back up `data/instance.config.json` securely (`chmod 0600`) alongside database backups.
5. **Single-Tenant User Model:**
   - All authenticated users (`admin` and `member`) currently have read visibility across all projects in the TraceBox instance (by design for small/medium teams). Do not use a single TraceBox instance for mutually untrusted external tenants without adding per-project ACLs.

---

*Note: Passing automated security tests verifies known attack vectors and regression invariants, not absolute security. Production deployments must still enforce TLS termination, firewall isolation, OS/container patching, and periodic secret rotation.*
