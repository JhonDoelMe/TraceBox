# TraceBox

[![Version](https://img.shields.io/badge/version-0.9.1-0ea5e9.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688.svg)](backend/app/main.py)

**TraceBox** — легкий, універсальний self-hosted сервіс для централізованого збору, групування й аналізу помилок (**FastAPI + Async SQLAlchemy + SQLite WAL / PostgreSQL + опціональний Redis + PWA Web UI**).

Створений як компактна, автономна альтернатива важким стекам на кшталт Sentry: споживає **~60–100 МБ RAM**, розгортається одним Docker-контейнером або автономним `install.zip`, працює в режимі **Zero-`.env` + Web Setup Wizard** і підтримує офіційні **Sentry SDK** без змін у клієнтському коді.

---

## Основні можливості (`v0.9.1`)

- **Zero-`.env` + Web Setup Wizard (`/setup`):** автогенерація криптостійкого `SECRET_KEY` у `data/instance.config.json` (`chmod 0600`), налаштування першого адміністратора через веб-інтерфейс і зберігання всіх параметрів брендингу, політик та лімітів у БД (`instance_settings`) без хардкоду доменів чи шляхів.
- **Сумісність із Sentry SDK:** прийом `POST /api/{project_id}/envelope/` (`gzip`/`deflate` із захистом від zip-bomb) і `POST /api/{project_id}/store/`, автоматичний **Sentry DSN** (`https://<key>@<host>/<project_id>`) у картці кожного API-ключа.
- **Повний комплект мікро-SDK (0 залежностей, із клієнтським Zero-Leak скраббером):**
  - Python / FastAPI ASGI — [sdk/python/tracebox.py](sdk/python/tracebox.py)
  - Browser / PWA / Capacitor — [sdk/js/tracebox.js](sdk/js/tracebox.js) (або напряму `https://<host>/sdk/tracebox.js`)
  - Node.js / Express — [sdk/node/tracebox-node.js](sdk/node/tracebox-node.js)
  - PHP / WordPress / Laravel — [sdk/php/tracebox.php](sdk/php/tracebox.php)
- **Публічний хаб `/downloads` та `/guides`:** завантаження будь-якого SDK із SHA-256 контрольними сумами та інтерактивні інструкції підключення для сторонніх систем без входу в адмінку.
- **Мультипроєктність і керовані API-ключі (`tbx_...`):**
  - Типи ключів `server` (бекенд) та `browser` (фронтенд із `allowed_origins` CORS-перевіркою).
  - 48-годинне (налаштовується 1–168 год) зашифроване (`Fernet`) вікно перегляду й копіювання ключа з можливістю дострокового блокування (`lock`), ротації в 1 клік (`rotate`) та відкликання (`revoke`).
- **Дедуплікація, агрегація severity та Release-aware регресії:**
  - Групування подій у `Issue` за стабільним SHA-256 fingerprint (тип винятку + нормалізований верхній in-app стекфрейм / повідомлення) та детермінована ескалація рівня серйозності (`debug < info < warning < error < fatal` без автопониження активних Issue).
  - Закриття Issue «у релізі» (наприклад, `6.6.5`) ігнорує запізнілі події зі старіших клієнтів (`<= 6.6.5`) і перевідкриває Issue з міткою регресії лише при появі помилки в новішій версії (`> 6.6.5`).
- **Сповіщення про помилки (Центр `🔔` + Web Push VAPID):** миттєві in-app сповіщення з бейджем і браузерні/PWA Push-сповіщення (автогенерація VAPID-ключів без `.env`), фільтр рівня, анти-спам cooldown і перехід на конкретний Issue по кліку.
- **Аналітичні PDF-звіти та масовий «Звіт для ШІ» (`Звіти` / `Помилки`):** конструктор звітів по проєкту, періоду, статусу й рівню з живим прев'ю, вивантаженням у A4 PDF (`fpdf2` + кирилиця `DejaVuSans`, `X-Report-SHA256`) та експортом компактного Markdown для LLM із авто-кластеризацією схожих помилок і лічильником токенів.
- **Універсальні Webhooks (HMAC-SHA256 + SSRF-захист):**
  - Асинхронний HTTP `POST` на події `new_issue` та `regression` із заголовками `X-TraceBox-Event`, `X-TraceBox-Timestamp`, `X-TraceBox-Signature: sha256=...`.
  - Вбудований SSRF-фільтр блокує `localhost`, `.local`/`.internal`, приватні/loopback/link-local/cloud-metadata IP (включно з DNS-резолвом) і відключає HTTP-редіректи.
- **Безпека та експлуатація:**
  - Рекурсивна санітизація секретів, токенів, паролів і PII у подіях (`[REDACTED]`).
  - Dual-Key Lockout у БД (`10` спроб IP+логін / `20` спроб на акаунт за 15 хв), серверне відкликання JWT (`jti` у таблиці `revoked_tokens` + Redis), CSP + Security Headers + CSRF Origin-check.
  - Анти-DoS обмеження: ліміт розміру тіла події, per-key rate limiting (RPM), ліміт збережених подій на Issue (`max_events_per_issue`), фонова retention-очистка.
  - Журнал аудиту (`audit_logs`), керування користувачами (`admin` / `viewer`), WAL-безпечний SQLite-бекап `.zip` із `SHA-256`.
- **Масштабування:** SQLite WAL із коробки + підтримка **PostgreSQL (`asyncpg`)** та опціонального **Redis** (`REDIS_URL`).
- **PWA Web UI:** 3-режимна тема (`Авто` / `Темна` / `Світла`), адаптивний мобільний інтерфейс із Drawer, інтерактивна SPA-навігація «Назад/Вперед» (History API), Zero-Trust Multi-Tenant воркспейси, Google OAuth 2.0 + самореєстрація, банер встановлення PWA, KPI-дашборд, масові операції та «Звіт для ШІ», нотатки, 24-годинний SVG-графік, інтерактивний Stack Trace, `Copy as cURL`, публічні юридичні сторінки `/license`, `/privacy`, `/terms`.

---

## Документація

| Документ | Опис |
|---|---|
| [CHANGELOG.md](CHANGELOG.md) | Повна історія релізів від `v0.1.0` до `v0.9.1` |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Архітектура, моделі БД, міграції Alembic `001`–`009`, пайплайн інгесту й Zero-`.env` |
| [docs/API_REFERENCE.md](docs/API_REFERENCE.md) | Повний довідник REST API (усі ендпоінти, авторизація, схеми, коди відповідей) |
| [docs/SDK_AND_INTEGRATION.md](docs/SDK_AND_INTEGRATION.md) | Підключення через Sentry SDK, Python/JS/Node/PHP SDK, cURL та прийом HMAC Webhooks |
| [docs/DEPLOYMENT_AND_SECURITY.md](docs/DEPLOYMENT_AND_SECURITY.md) | Розгортання (Docker, `install.zip`, Nginx, PostgreSQL/Redis), бекапи та модель безпеки |
| [AUDIT_REPORT.md](AUDIT_REPORT.md) | Незалежний технічний аудит та реєстр виправлених дефектів (`v0.8.2`) |
| [SECURITY_REPORT.md](SECURITY_REPORT.md) | Модель загроз, перевірені механізми захисту та залишкові ризики |
| [FIXES_REPORT.md](FIXES_REPORT.md) | Перелік змінених файлів, технічних рішень і регресійних тестів |
| [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md) | Чекліст готовності до Production, змінні середовища, Docker/Nginx/PG/Redis та Backup/Restore |
| [AGENTS.md](AGENTS.md) | Правила розробки, тестування й релізів для розробників і ШІ-агентів |

---

## Швидкий запуск

### 1. Docker Compose (Zero-`.env`, рекомендовано)

```bash
git clone <repo-url> /opt/tracebox
cd /opt/tracebox
mkdir -p data && sudo chown 10001:10001 data
docker compose up -d --build
```

Контейнер слухає `127.0.0.1:8095` (і може приймати трафік через Reverse Proxy). Підключіть Nginx/Caddy за шаблоном [deploy/nginx.conf.example](deploy/nginx.conf.example) та відкрийте веб-інтерфейс — автоматично запуститься майстер `/setup`.

### 2. Автономний пакет без Docker (`install.zip`)

```bash
python scripts/build_install_zip.py
# Створює dist/tracebox-v0.9.1-install.zip та .sha256
```

Розпакуйте архів на цільовому сервері та запустіть:
- **Linux / macOS:** `./start.sh`
- **Windows (PowerShell):** `.\start.ps1`

### 3. Локальна розробка та тести

```bash
cd backend
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows:       .venv\Scripts\activate
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8095 --reload
```

Запуск повного набору тестів (44 тести):

```bash
cd backend
pytest -v
```

---

## Швидке підключення клієнта

### Офіційний Sentry SDK (Python / JS / React / Flutter / Go / PHP)

```python
import sentry_sdk

sentry_sdk.init(
    dsn="https://tbx_YOUR_API_KEY@tracebox.example.com/1",
    environment="production",
    release="1.0.0",
)
```

### Вбудований Python / FastAPI SDK (0 залежностей)

```python
import tracebox

tracebox.init(
    url="https://tracebox.example.com",
    api_key="tbx_YOUR_SERVER_KEY",
    environment="production",
    release="1.0.0",
)
tracebox.install_fastapi(app)
```

Детальніше про налаштування SDK, браузерну інтеграцію та Webhooks дивіться у [docs/SDK_AND_INTEGRATION.md](docs/SDK_AND_INTEGRATION.md).

---

## Ліцензія та авторство

Розповсюджується за ліцензією **MIT** — дивіться файл [LICENSE](LICENSE).  
© MAXI-UA LLC.
