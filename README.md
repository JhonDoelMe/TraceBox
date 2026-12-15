# TraceBox

Легкий, універсальний self-hosted сервіс для відстеження помилок (**FastAPI + SQLite WAL / PostgreSQL + опціональний Redis + PWA Web UI**).  
Створений як незалежна альтернатива важкому Sentry: ~60–100 МБ RAM, один Docker-контейнер або автономний `install.zip`, **Zero-`.env` + Web Setup Wizard**, повна сумісність із офіційним **Sentry SDK**.

## Можливості (`v0.6.0`)
- **Zero-`.env` + Web Setup Wizard (`/setup`):** автогенерація `SECRET_KEY` у `data/instance.config.json` (`0600`), перший вхід через веб-майстер, усі налаштування брендингу, політик і лімітів у БД.
- **Повна сумісність із Sentry SDK:** прийом `POST /api/{project_id}/envelope/` (`gzip`/`deflate` із захистом від zip-bomb) і `POST /api/{project_id}/store/`, автоматичний **Sentry DSN** у картці кожного ключа (`https://<key>@<host>/<project_id>`).
- **Власні мікро-SDK (0 залежностей):** `sdk/python/tracebox.py` та `sdk/js/tracebox.js`.
- **Мультипроєктність і API-ключі (`tbx_...`):** `server` / `browser` ключі з `allowed_origins`, 48-годинне зашифроване (`Fernet`) вікно перегляду й копіювання, ротація ключа в 1 клік, `Cache-Control: no-store`.
- **Release-aware регресії:** закриття Issue «до релізу» (напр. `6.6.5`) ігнорує пізні події зі старіших APK/кешів (`<= 6.6.5`) і відкриває регресію лише при поверненні помилки в новішій версії (`> 6.6.5`).
- **Універсальні Webhooks:** HTTP POST при `new_issue` / `regression` із підписом `X-TraceBox-Signature: sha256=...` (HMAC-SHA256) та жорстким SSRF-захистом (блокування loopback, приватних мереж, cloud metadata IP та редіректів).
- **Безпека та експлуатація:** рекурсивна санітизація секретів (`[REDACTED]`), Dual-Key Lockout у БД, серверне відкликання JWT (`revoked_tokens`), CSP + Security Headers + CSRF Origin-check, анти-DoS ліміт подій на Issue, журнал аудиту (`audit_logs`), повне керування користувачами, бекап SQLite `.zip` + `SHA-256`.
- **Масштабування:** SQLite WAL за замовчуванням + підтримка **PostgreSQL (`asyncpg`)** та опціонального **Redis** (`REDIS_URL`).
- **PWA Web UI:** 3-режимна тема (`Авто` / `Темна` / `Світла`), адаптивна мобільна версія з Drawer, банер встановлення PWA з «Пізніше», KPI-дашборд, масові дії, нотатки, 24-год SVG-графік, Stack Trace, `Copy as cURL`, «Звіт для AI», публічні сторінки `/license`, `/privacy`, `/terms`.

---

## Швидкий запуск (Docker, Zero-`.env`)
```bash
git clone <repo-url> /opt/tracebox
cd /opt/tracebox
mkdir -p data && sudo chown 10001:10001 data
docker compose up -d --build
```
Відкрийте веб-інтерфейс через Nginx/Caddy (шаблон у [deploy/nginx.conf.example](deploy/nginx.conf.example)) і пройдіть майстер `/setup`.

## Автономний пакет без Docker (`install.zip`)
```bash
python scripts/build_install_zip.py
# Створює dist/tracebox-v0.6.0-install.zip + .sha256
# Розпакуйте на сервері та запустіть ./start.sh (Linux/macOS) або .\start.ps1 (Windows)
```

---

## Підключення клієнтів

### Варіант 1 — Офіційний Sentry SDK (Python, JS, React, Flutter, Go, PHP...)
```python
import sentry_sdk

sentry_sdk.init(
    dsn="https://tbx_YOUR_KEY@tracebox.example.com/1",
    environment="production",
    release="1.0.0",
)
```

### Варіант 2 — Наші мікро-SDK без залежностей
- **Python / FastAPI:** `sdk/python/tracebox.py`
- **Browser / PWA / Capacitor:** `sdk/js/tracebox.js`

---

## Тести
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux:   source .venv/bin/activate
pip install -r requirements.txt
pytest -v
```
