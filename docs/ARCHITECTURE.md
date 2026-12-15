# Архітектура TraceBox (`v0.6.0`)

Цей документ описує внутрішню будову **TraceBox**, потоки обробки даних, модель БД, механізм Zero-`.env` запуску та стратегію масштабування.

---

## 1. Загальна схема компонентів

```text
  ┌─────────────────────────────────────────────────────────────────────┐
  │                         Клієнтські додатки                          │
  │   • Sentry SDK (Python/JS/Flutter/Go) -> /api/{id}/envelope|store   │
  │   • TraceBox Python SDK / JS SDK      -> /api/v1/ingest             │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ HTTPS (Nginx / Caddy Reverse Proxy)
                                  ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │                      TraceBox (FastAPI Async)                       │
  │  ┌──────────────┐  ┌────────────────┐  ┌─────────────────────────┐  │
  │  │ Auth & RBAC  │  │ Ingest / Sentry│  │ Admin / Issues / System │  │
  │  │ JWT + jti    │  │ Zip-bomb guard │  │ Setup / Settings / Audit│  │
  │  │ Dual Lockout │  │ Rate Limiter   │  │ WAL Backup / Webhooks   │  │
  │  └──────┬───────┘  └───────┬────────┘  └────────────┬────────────┘  │
  │         │                  ▼                        │               │
  │         │     ┌──────────────────────────┐          │               │
  │         │     │ Sanitizer -> Fingerprint │          │               │
  │         │     │ -> Dedup / SemVer Regr.  │          │               │
  │         │     └────────────┬─────────────┘          │               │
  │         └──────────────────┼────────────────────────┘               │
  │                            ▼                                        │
  │     ┌────────────────────────────────┐    ┌──────────────────────┐  │
  │     │ SQLAlchemy Async + Alembic 005 │    │ Redis (опціонально)  │  │
  │     │  SQLite WAL  або  PostgreSQL   │    │ Rate limit + Revoked │  │
  │     └────────────────────────────────┘    └──────────────────────┘  │
  │                                                                     │
  │  Статичний SPA / PWA (frontend/index.html, app.js, app.css, sw.js)  │
  └─────────────────────────────────────────────────────────────────────┘
```

---

## 2. Структура модулів

### Backend (`backend/app/`)
| Модуль | Відповідальність |
|---|---|
| `main.py` | Ініціалізація FastAPI, `lifespan` (bootstrap, міграції, retention-loop, Redis), middleware безпеки (Security Headers, CSRF Origin-check), роздача SPA/PWA. |
| `config.py` | Pydantic-настройки (`Settings`), санітизація `DATABASE_URL`, інтеграція з `data/instance.config.json`, production-валідація. |
| `core/bootstrap.py` | Читання/запис `data/instance.config.json` (`chmod 0600`), генерація криптостійкого `SECRET_KEY`. |
| `database.py` | Асинхронний рушій SQLAlchemy (`aiosqlite` із WAL/`busy_timeout` або `asyncpg` для PostgreSQL), фабрика сесій `get_db`. |
| `deps.py` | FastAPI-залежності: витяг поточного користувача з JWT (з перевіркою `jti` revocation), перевірка ролі `admin`, визначення реального IP клієнта через `trusted_proxies`. |
| `models.py` | Декларативні ORM-моделі (11 таблиць). |
| `schemas.py` | Pydantic v2 схеми запитів і відповідей API. |
| `routers/` | 11 спеціалізованих роутерів: `auth`, `health`, `ingest`, `issues`, `legal`, `projects`, `sentry`, `settings`, `setup`, `system`, `webhooks`. |
| `services/ingest.py` | Ядро інгесту: санітизація, fingerprinting, створення/оновлення `Issue`, анти-DoS обрізання подій на Issue, release-aware регресії, фонова відправка Webhooks. |
| `services/sentry_adapter.py` | Парсинг Sentry Envelope (NDJSON) і Store JSON у нормалізований `IngestEventRequest`. |
| `services/sanitizer.py` | Рекурсивне маскування чутливих ключів, Bearer/JWT-токенів, API-ключів та паролів у URL (`[REDACTED]`). |
| `services/fingerprint.py` | Детермінований SHA-256 fingerprint за типом помилки, in-app стекфреймом або нормалізованим повідомленням. |
| `services/releases.py` | Парсинг і порівняння релізних версій (SemVer із підтримкою префікса `v`, pre-release та fallback-порівняння). |
| `services/webhooks.py` | SSRF-валідатор URL/DNS, HMAC-SHA256 підпис, асинхронна доставка без редіректів. |
| `services/auth_security.py` | Dual-Key Lockout у БД (`login_attempts`) і керування списком відкликаних JWT (`revoked_tokens` + Redis). |
| `services/rate_limiter.py` | Sliding-window / fixed-window лімітер по API-ключу (in-memory або через Redis при наявності `REDIS_URL`). |
| `services/retention.py` | Фоновий цикл та ручна очистка застарілих подій, порожніх Issue та прострочених `revoked_tokens`. |
| `services/settings.py` | Runtime-кеш і збереження 11 налаштувань інстансу в таблиці `instance_settings`. |
| `services/audit.py` | Запис подій безпеки та адміністративних дій у `audit_logs`. |

### Frontend (`frontend/`)
- Без збірників і зовнішніх JS-фреймворків: `index.html`, `js/app.js`, `css/app.css`.
- Підтримка PWA (`manifest.json`, `sw.js` із версіонованим кешем `tracebox-v0.6.0`, набір іконок у `frontend/icons/`).
- Повна динамічна конфігурація з `GET /api/v1/public-config` (назва інстансу, версія, організація, посилання).

---

## 3. Модель бази даних (11 таблиць, Alembic `001`–`005`)

| Таблиця | Модель | Призначення |
|---|---|---|
| `users` | `User` | Облікові записи Web UI (`admin`, `viewer`), хеш пароля PBKDF2/bcrypt, статус `is_active`. |
| `projects` | `Project` | Проєкти-джерела помилок (`slug`, `name`, `platform`, індивідуальний `retention_days`). |
| `api_keys` | `ApiKey` | Ключі прийому подій (`key_hash` SHA-256, `key_prefix`, `encrypted_key` Fernet + `reveal_until`, `key_type`: `server`/`browser`, `allowed_origins`, `rate_limit_rpm`). |
| `issues` | `Issue` | Агреговані групи помилок (`fingerprint`, `title`, `culprit`, `level`, `status`: `open`/`resolved`/`ignored`, `is_regression`, `events_count`, `last_release`, `resolved_in_release`). |
| `events` | `Event` | Окремі екземпляри подій (санітизовані `stacktrace_json`, `request_json`, `user_json`, `tags_json`, `extra_json`, `breadcrumbs_json`). |
| `issue_notes` | `IssueNote` | Коментарі інженерів до конкретного Issue. |
| `instance_settings` | `InstanceSetting` | Key-value налаштування інстансу (брендинг, контакти, політики та ліміти). |
| `revoked_tokens` | `RevokedToken` | Список відкликаних JWT (`jti`, `expires_at`). |
| `login_attempts` | `LoginAttempt` | Стан Dual-Key Lockout (`ip:<ip>:<user>` та `acct:<user>`). |
| `audit_logs` | `AuditLog` | Незмінюваний журнал дій адміністраторів і подій безпеки. |
| `project_webhooks` | `ProjectWebhook` | Налаштовані Webhook-приймачі проєкту (`url`, `secret_encrypted`, `events_csv`, останній HTTP-статус). |

### Історія міграцій Alembic
1. `001_initial_schema` — базові таблиці `users`, `projects`, `api_keys`, `issues`, `events`.
2. `002_v020_keys_notes` — поля `encrypted_key`/`reveal_until` у `api_keys`, таблиця `issue_notes`.
3. `003_instance_settings` — таблиця `instance_settings`.
4. `004_v040_security_audit` — таблиці `revoked_tokens`, `login_attempts`, `audit_logs`.
5. `005_v060_releases_webhooks` — поле `resolved_in_release` у `issues`, таблиця `project_webhooks`.

---

## 4. Потік Zero-`.env` ініціалізації

1. При старті `Settings.apply_bootstrap_config(auto_generate_secret=True)` перевіряє наявність `data/instance.config.json`.
2. Якщо `SECRET_KEY` не задано через змінні оточення — він завантажується з `instance.config.json`, або автоматично генерується (48+ байтів високої ентропії) та зберігається з правами `0600`.
3. Якщо в таблиці `users` немає жодного користувача і не задано `ADMIN_PASSWORD` через env — сервер переходить у стан `needs_setup = true`.
4. Веб-інтерфейс відкриває майстер `/setup` (`POST /api/v1/setup/complete`), який атомарно створює першого адміністратора та зберігає стартові параметри інстансу в `instance_settings`. Після цього ендпоінт `/api/v1/setup/complete` блокується (`409 Conflict`).

---

## 5. Пайплайн прийому події та Release-aware регресій

1. **Автентифікація та ліміти:** перевірка `X-API-Key` (або `X-Sentry-Auth`/`?sentry_key=`), перевірка `allowed_origins` для `browser`-ключів, ліміт розміру тіла (`max_event_body_bytes`, захист від zip-bomb), rate limit (`rate_limit_rpm`).
2. **Нормалізація та санітизація:** для Sentry-ендпоінтів payload перетворюється через `sentry_adapter.py`; далі `sanitizer.py` рекурсивно замінює чутливі дані на `[REDACTED]`.
3. **Fingerprinting:** обчислюється SHA-256 fingerprint (або береться кастомний `fingerprint` з події).
4. **Оновлення або створення `Issue`:**
   - Якщо `Issue` не існує — створюється новий зі статусом `open` та ставиться в чергу webhook-подія `new_issue`.
   - Якщо `Issue` має статус `resolved`:
     - Коли задано `resolved_in_release` і подія містить `release`: якщо `event.release <= issue.resolved_in_release`, регресія **не** піднімається (пізня подія зі старої збірки).
     - Якщо `event.release > issue.resolved_in_release` (або `resolved_in_release` не задано) — `Issue` перевідкривається (`status = "open"`, `is_regression = true`) і запускається webhook-подія `regression`.
   - Якщо кількість збережених подій в `Issue` перевищує `max_events_per_issue`, найстаріші події автоматично підрізаються (лічильник `events_count` при цьому зберігає реальну сумарну кількість).
