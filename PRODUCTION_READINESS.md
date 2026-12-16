# TraceBox — Production Readiness Guide (`PRODUCTION_READINESS.md`)

- **Version:** `v0.8.2`
- **Status:** **READY FOR PRODUCTION** (for small/medium self-hosted deployments on SQLite WAL, and multi-worker deployments with PostgreSQL + Redis — subject to completing live staging smoke tests when running PostgreSQL/Redis).

---

## 1. Pre-Deployment Checklist

- [x] **Streaming body size limits & decompression bomb defense** enforced on `/api/v1/ingest`, `/api/{id}/envelope`, `/api/{id}/store`.
- [x] **Atomic initial admin initialization** prevents race conditions during `/setup` and multi-worker startup.
- [x] **SSRF & DNS rebinding protection** enforced via IP-pinned TCP connections (`_PinnedIPNetworkBackend`), `follow_redirects=False`, and Web Push endpoint checks.
- [x] **Idempotent ingest (`event_id`) & atomic issue counting** prevents duplicate events and lost counts on retries/bursts.
- [x] **Webhook reliability** with exponential backoff retries, `X-TraceBox-Delivery` dedup IDs, and graceful shutdown task draining.
- [x] **Non-root container (`UID 10001`)**, `cap_drop: [ALL]`, `no-new-privileges`, `pids_limit: 128`, `HEALTHCHECK /health/ready`.
- [x] **Alembic migrations `001`–`007`** verified full round-trip (`upgrade head → downgrade base → upgrade head`) and Zero-`.env` compatible.
- [x] **Zero-Leak scrubbing** active across all 4 client SDKs and server ingest pipeline.

---

## 2. Environment Variables & Zero-`.env` Mode

TraceBox operates **Zero-`.env` by default**: on first boot it auto-generates a 64-hex-char `SECRET_KEY` into `data/instance.config.json` (`0600`) and unlocks the one-time `/setup` wizard until the first admin is created.

### Recommended / Optional Environment Variables

| Variable | Required in Prod? | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `APP_ENV` | **Yes** | `production` (Compose) | Enables `Secure` cookies, disables `/docs` & `/openapi.json`, enforces `SECRET_KEY` strength check (`>= 32` chars). |
| `SECRET_KEY` | Auto (`instance.config.json`) or Env | Auto-generated | Signs JWTs and encrypts 48h key previews, webhook secrets, and VAPID private keys. **Back this up securely.** |
| `DATABASE_URL` | Optional | `sqlite+aiosqlite:////app/data/tracebox.db` | Switch to `postgresql+asyncpg://user:pass@host:5432/tracebox` for multi-worker or >100k events/day workloads. |
| `REDIS_URL` | Optional | *(empty)* | Recommended for multi-worker deployments (`redis://redis:6379/0`): enables atomic Lua rate limiting, shared JWT revocation cache, and shared notification cooldowns. Falls back gracefully if unreachable. |
| `TRACEBOX_INSTANCE_CONFIG` | Optional | `/app/data/instance.config.json` | Persistent JSON path for Zero-`.env` bootstrap config (`chmod 0600`). |
| `TRUSTED_PROXIES` | Recommended | `127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8,192.168.0.0/16` | Restrict to your exact reverse proxy IP/CIDR (e.g. `127.0.0.1,172.17.0.1`) so untrusted clients cannot spoof `X-Forwarded-*`. |
| `FORWARDED_ALLOW_IPS` | Recommended | `127.0.0.1,172.17.0.1` | Passed to `uvicorn --forwarded-allow-ips`. Must match your reverse proxy address. |
| `UI_ALLOWED_ORIGINS` | Optional | *(empty)* | Only set if UI is served from a separate origin from the API. |
| `ADMIN_PASSWORD` | Optional | *(unset -> `/setup` wizard)* | Optional headless bootstrap (`>= 12` chars in production). Leave unset to use `/setup`. |

---

## 3. Recommended Production Architecture

### Tier A — Single-Node Self-Hosted (Up to ~50k events/day)
- **Workers:** `1` Uvicorn worker (recommended for SQLite WAL to minimize write-lock contention).
- **Database:** SQLite in WAL mode (`PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`).
- **Docker Resources:** `mem_limit: 256m`, `pids_limit: 128`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs: [/tmp:size=32m,noexec,nosuid]`.

### Tier B — High-Throughput / Multi-Worker Production (>50k events/day)
- **Workers:** `2–4` Uvicorn workers (`--workers 2`).
- **Database:** **PostgreSQL 15+** via `asyncpg` (`pool_size=10`, `max_overflow=20`, `pool_recycle=1800`, `pool_pre_ping=True`).
- **Cache/Coordination:** **Redis 7+** for cross-worker atomic rate limiting, JWT revocation fast-path, and notification cooldowns.
- **Docker Resources:** `mem_limit: 512m` (128–200 MB per worker), `pids_limit: 256`.

### Reverse Proxy (Nginx)
Use `deploy/nginx.conf.example`:
- Enforce HTTPS with TLS 1.2+/1.3 and `Strict-Transport-Security`.
- Set `client_max_body_size` to match or slightly exceed `max_event_body_bytes` (default `512k`; increase to `2m` if raised in Admin Settings).
- Forward `Host`, `X-Forwarded-Host`, `X-Real-IP`, `X-Forwarded-For`, and `X-Forwarded-Proto`.
- Add Nginx `limit_req_zone` on `/api/v1/auth/login` and `/api/v1/ingest` as an outer L7 defense layer.

---

## 4. Security Operations

1. **Browser API Keys:** Always specify exact `Allowed Origins` (e.g., `https://app.example.com`) for every `browser` key. Never embed `server` keys in client-side code.
2. **48-Hour Key Reveal:** Lock (`🔒`) newly created API keys immediately after pasting them into client deployments.
3. **Custom Scrubbing Patterns:** Configure project-specific secret prefixes under **Settings → Безпека і Маскування** and verify with the live Sanitizer Tester.
4. **Secret Protection:** Keep `data/instance.config.json` readable only by UID `10001` (`chmod 0600`). Never commit `data/` or `.env` to version control.

---

## 5. Backup & Restore Runbook

### SQLite (WAL-Safe)
- **Backup (UI / API):** Admin → Settings → Сховище і Бекапи → **Download Backup (`.zip`)** (`GET /api/v1/system/backup`), which uses `sqlite3.backup()` and returns `X-Backup-SHA256`.
- **Backup (Automated Cron):**
  ```bash
  # Consistent online snapshot + instance config
  sqlite3 /opt/tracebox/data/tracebox.db ".backup '/backups/tracebox-$(date +%F).db'"
  cp -p /opt/tracebox/data/instance.config.json /backups/instance.config.json
  ```
- **Restore:**
  ```bash
  docker compose down
  rm -f /opt/tracebox/data/tracebox.db-wal /opt/tracebox/data/tracebox.db-shm
  cp /backups/tracebox-YYYY-MM-DD.db /opt/tracebox/data/tracebox.db
  cp /backups/instance.config.json /opt/tracebox/data/instance.config.json
  chown 10001:10001 /opt/tracebox/data/tracebox.db /opt/tracebox/data/instance.config.json
  chmod 0600 /opt/tracebox/data/instance.config.json
  docker compose up -d
  ```
- **SQLite Backup Size Caution:** One-click HTTP ZIP backup builds the archive in RAM; once `tracebox.db` exceeds ~100 MB, switch to cron `sqlite3 .backup` or migrate to PostgreSQL.

### PostgreSQL
- **Backup:** `pg_dump --format=custom --no-owner "$PG_URL" > tracebox-$(date +%F).dump` + copy `data/instance.config.json`.
- **Restore:** `pg_restore --clean --if-exists --dbname="$PG_URL" tracebox-YYYY-MM-DD.dump`, then run `alembic upgrade head`.

---

## 6. Monitoring & Upgrades

- **Liveness Probe:** `GET /health/live` → `200 {"status":"ok","service":"TraceBox","version":"0.8.2"}`
- **Readiness Probe:** `GET /health/ready` → `200 {"status":"ready","redis":"disabled|connected|fallback"}` (`503` if DB unreachable).
- **Zero-Manual-Step Upgrades:** Docker `CMD` runs `alembic upgrade head` automatically before starting Uvicorn. Always take a DB backup before upgrading across minor versions.

---

## 7. Known Limitations

1. **In-Process Background Delivery:** Webhooks and Web Push jobs run in tracked in-process asyncio tasks with shutdown drain (5s timeout). If the container is hard-killed (`SIGKILL`) mid-flight, queued webhook retries in RAM are not persisted to disk; durable job queues (e.g., Postgres/Redis outbox) are recommended for strict at-least-once enterprise SLAs.
2. **CSP `'unsafe-inline'`:** Retained for the pre-paint theme script and public hub inline styles; planned for removal in `v0.9.0`.
3. **Single-Tenant Visibility:** All authenticated users share project visibility; role separation is `admin` vs `member` (no per-project RBAC yet).
4. **SQLite Multi-Worker Caution:** Do not run `uvicorn --workers > 1` against SQLite; use PostgreSQL + Redis when scaling horizontally.
