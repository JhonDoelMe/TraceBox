# Changelog

Усі суттєві зміни проєкту **TraceBox** фіксуються в цьому файлі.  
Формат базується на [Keep a Changelog](https://keepachangelog.com/uk/1.1.0/), версіонування — [Semantic Versioning](https://semver.org/).

---

## [0.8.1] - 2026-12-16

### Changed
- **Industrial Graphite UI/UX & PWA Polish (`frontend/css/app.css`, `frontend/index.html`, `frontend/js/app.js`, `frontend/manifest.json`):**
  - Уніфіковано темну та світлу палітри (Industrial Graphite `#141415` / `#19191b` / `#232325` і світла `#fafafa` / `#ffffff` / `#f4f4f5`) із делікатними `8%` hairlines, `tabular-nums` для KPI та лічильників, `:focus-visible` та кривою анімації `--ease-out`.
  - Виправлено синтаксичний розрив блоку `.toast` у `frontend/css/app.css`.
  - Замінено емодзі в навігації, шторці, панелі сповіщень, підвкладках налаштувань, профілі та футері на уніфіковану SVG-іконографію (`stroke-width="1.5"`).
  - Синхронізовано `<meta name="theme-color">` і `manifest.json` (`#141415` / `#fafafa`), а також публічний хаб (`/downloads`, `/guides`) і юридичні сторінки (`/privacy`, `/terms`, `/license`).
- **Політики, умови та документація (`backend/app/routers/legal.py`, `README.md`, `AGENTS.md`, `docs/*`):**
  - Актуалізовано Політику конфіденційності (`/privacy`) та Умови використання (`/terms`): додано положення про Web Push VAPID-ключі, Zero-Leak скраббер, PDF-звіти, HMAC webhooks та відповідальність за резервні копії.
  - Синхронізовано всі версії в коді, `sw.js` (`tracebox-v0.8.1`), `README.md`, `AGENTS.md` та `docs/*`.

---

## [0.8.0] - 2026-12-15

### Added
- **Система сповіщень про помилки — Центр сповіщень (`🔔`) + Web Push VAPID (міграція `007_v080_notifications_push`):**
  - Таблиці `notifications` та `push_subscriptions`, автогенерація ECDSA P-256 VAPID-ключів із шифруванням приватного ключа (`Fernet`) у `instance_settings` (Zero-`.env`).
  - API: `GET /api/v1/notifications`, `POST /{id}/read`, `POST /read-all`, `DELETE /clear`, `GET /vapid-public-key`, `POST /subscribe`, `POST /unsubscribe`, `POST /test-push`.
  - Автоматична відправка при `new_issue` та `regression` з урахуванням правил у новій підвкладці **Налаштування → 🔔 Сповіщення** (`notify_enabled`, `notify_new_issue`, `notify_regression`, `notify_min_level`, `notify_cooldown_seconds`).
  - Оновлено `frontend/sw.js` (`tracebox-v0.8.0`): обробка `push` та `notificationclick` із переходом напряму на `/#issue-{id}`; дзвіночок `🔔` із бейджем непрочитаних у шапці та перемикач Web Push у шторці й у профілі.
- **Пункт меню «📄 Звіти» — аналітичні звіти виключно у PDF (`backend/app/services/reports.py`, `backend/app/routers/reports.py`):**
  - Конструктор із фільтрами (проєкт, період 24 год / 7 / 30 / 90 днів або довільні дати, статус, рівень) і живим KPI-прев'ю (`GET /api/v1/reports/summary`).
  - Генерація багатосторінкового A4 PDF (`GET /api/v1/reports/export-pdf`, `fpdf2` + `DejaVuSans` для 100% кирилиці, KPI, розподіл за рівнями/проєктами/середовищами/релізами, таблиця Issues + нотатки, `X-Report-SHA256`).
- **Тести (`backend/tests/test_v080_notifications_reports.py`):** **44** автотести + перевірка round-trip Alembic `001`–`007`.

---

## [0.7.0] - 2026-12-15

### Added
- **Дворівневий Zero-Leak скраббер секретів (`backend/app/services/sanitizer.py` + усі 4 клієнтські SDK):**
  - Серверний скраббер маскує на `[REDACTED]` JWT-токени, `Bearer`/`Basic`/`Token`, паролі в URL (`postgresql://user:PASS@host`, `redis://...`), чутливі query-параметри (`?token=`, `?api_key=`, `?sentry_key=`), ключі Telegram/Google/Firebase/GitHub/GitLab/AWS/OpenAI/Stripe/Slack, приватні PEM-ключі, інлайн-пари `password=...` та Luhn-валідні номери платіжних карток.
  - Додано кастомні рядки маскування в `instance_settings` (`custom_scrub_patterns`) та адмінський інтерактивний тестер `POST /api/v1/system/test-sanitizer`.
- **Повний комплект Zero-Dependency SDK / плагінів (`sdk/`):**
  - Оновлено `sdk/python/tracebox.py` та `sdk/js/tracebox.js` клієнтським скраббером секретів до відправки.
  - Додано однофайловий PHP / WordPress / Laravel SDK (`sdk/php/tracebox.php`, PHP 8.0+, 0 залежностей).
  - Додано однофайловий Node.js / Express / Fastify SDK (`sdk/node/tracebox-node.js`, Node 18+, 0 залежностей).
- **Публічні сторінки завантажень і документації (`backend/app/routers/public_hub.py`):**
  - `GET /downloads` — сторінка скачування всіх SDK, `docker-compose.yml`, `nginx.conf.example` та `install.zip` із SHA-256 контрольними сумами.
  - `GET /guides` — інтерактивний довідник підключення (Python, Browser/PWA, Node.js, PHP/WordPress, Sentry SDK, Webhooks HMAC) з автопідстановкою URL інстансу.
  - `GET /sdk/tracebox.js` (пряме підключення з CORS `*`), `GET /downloads/file/{file_id}` (строгий allowlist без path traversal) та `GET /api/v1/downloads/catalog`.
- **Інформативний профіль та глобальний вихід із сесій (міграція `006_v070_user_sessions`):**
  - Поля `last_login_at`, `last_login_ip`, `tokens_valid_after` у таблиці `users`.
  - Ендпоінти `GET /api/v1/auth/profile` (деталі сесії, `jti`, IP, User-Agent, статистика та 10 останніх дій користувача) і `POST /api/v1/auth/logout-all` (негайне відкликання всіх активних JWT користувача на всіх пристроях).
- **Впорядковані вкладки налаштувань (`frontend/index.html`, `frontend/js/app.js`):**
  - Розділено адміністрування на 5 чистих підвкладок: **🎨 Брендинг і Legal**, **🛡️ Безпека і Маскування** (з живим тестером скраббера), **🗄️ Сховище і Бекапи**, **👥 Користувачі**, **📜 Аудит** (із фільтром за дією).
- **Тести (`backend/tests/test_v070_security_profile_hub.py`):** **41** автотест + перевірка round-trip Alembic `001`–`006`.

---

## [0.6.0] - 2026-12-15

### Added
- **Release-aware регресії (`backend/app/services/releases.py`, міграція `005_v060_releases_webhooks`):**
  - Поле `resolved_in_release` у моделі `Issue` та при оновленні статусу `PATCH /api/v1/issues/{issue_id}` / масових діях `POST /api/v1/issues/bulk`.
  - Семантичне порівняння версій (SemVer): події зі старіших або рівних релізів (`<= resolved_in_release`) не викликають хибну регресію; перевідкриття з міткою `is_regression = true` спрацьовує лише для новішого релізу (`> resolved_in_release`).
- **Універсальні Webhooks із HMAC-SHA256 та SSRF-захистом (`backend/app/routers/webhooks.py`, `backend/app/services/webhooks.py`):**
  - Модель `ProjectWebhook` (`project_webhooks`) із зашифрованим секретом (`Fernet`).
  - Повний CRUD API (`GET/POST/PATCH/DELETE /api/v1/projects/{project_id}/webhooks`) та тестова відправка `POST .../test`.
  - Підтримка подій `new_issue` та `regression`, заголовки `X-TraceBox-Event`, `X-TraceBox-Timestamp`, `X-TraceBox-Signature: sha256=<hmac>`.
  - Жорсткий SSRF-фільтр (`validate_webhook_url`): заборона `localhost`, `.local`/`.internal`, приватних/loopback/link-local/metadata IP (перевіряється і DNS-резолв), `follow_redirects=False`.
  - UI-секція керування Webhooks у вкладці «Проєкти та ключі».
- **Автономний пакувальник `install.zip` (`scripts/build_install_zip.py`):**
  - Збирає `dist/tracebox-v0.6.0-install.zip` + `.sha256` зі скриптами запуску `start.sh` (Linux/macOS) та `start.ps1` (Windows) для розгортання без Docker і без `.env`.
- **Тести (`backend/tests/test_v060_releases_webhooks.py`):** покриття SemVer-регресій, SSRF-захисту, HMAC-підпису та CRUD Webhooks (разом **38 тестів**).

---

## [0.5.0] - 2026-12-15

### Added
- **Повна сумісність із офіційним Sentry SDK (`backend/app/routers/sentry.py`, `backend/app/services/sentry_adapter.py`):**
  - Ендпоінти `POST /api/{project_id}/envelope/` (та без trailing slash) і `POST /api/{project_id}/store/`.
  - Підтримка авторизації через `X-Sentry-Auth`, `Authorization`, query-параметр `?sentry_key=...` та `X-API-Key`.
  - Безпечна декомпресія `Content-Encoding: gzip` / `deflate` із поблочним контролем максимального розміру (захист від zip-bomb, повертає `413 Content Too Large`).
  - Конвертація Sentry envelope/event payload (exceptions, frames, breadcrumbs, request, user, tags, contexts/extra) у внутрішній формат TraceBox із санітизацією секретів і дедуплікацією.
- **UI підтримка Sentry DSN:**
  - Автоматична генерація та копіювання Sentry DSN (`https://<key>@<host>/<project_id>`) у картці API-ключа (в межах 48-годинного вікна перегляду) і вкладка **Sentry SDK** у блоці Quickstart.
- **Тести (`backend/tests/test_v050_sentry.py`):** перевірка Envelope/Store інгесту, gzip, zip-bomb лімітів, CORS `allowed_origins` і авторизації ключів.

---

## [0.4.0] - 2026-12-15

### Added
- **Zero-`.env` Bootstrap та Web Setup Wizard (`backend/app/core/bootstrap.py`, `backend/app/routers/setup.py`):**
  - Автогенерація `SECRET_KEY` у `data/instance.config.json` (`0600`) при першому запуску без `.env`.
  - Ендпоінти `GET /api/v1/setup/status` та `POST /api/v1/setup/complete` для безпечного первинного створення адміністратора та базових параметрів інстансу.
- **Security Hardening (`backend/app/services/auth_security.py`, міграція `004_v040_security_audit`):**
  - Dual-Key Lockout у БД (`login_attempts`): ліміт `10` невдалих спроб за `(IP, username)` та `20` спроб за `username` протягом 15 хв із блокуванням на 15 хв (`429 Too Many Requests` + `Retry-After`).
  - Серверне відкликання JWT (`revoked_tokens`, `jti` + опціональний Redis-кеш) при `POST /api/v1/auth/logout` та зміні пароля.
  - Security Headers (CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`) та CSRF Origin-перевірка.
  - Анти-DoS обмеження кількості збережених подій на одне Issue (`max_events_per_issue`).
- **Журнал аудиту та адміністрування (`backend/app/services/audit.py`, `backend/app/routers/system.py`):**
  - Таблиця `audit_logs` і перегляд `GET /api/v1/system/audit`.
  - Статус системи `GET /api/v1/system/status`, ручний запуск очищення `POST /api/v1/system/maintenance`, WAL-безпечний SQLite-бекап `GET /api/v1/system/backup` (`.zip` із `SHA-256`).
  - Повне керування користувачами (`GET/POST/PATCH/DELETE /api/v1/users`) із ролями `admin` / `viewer`.
- **Готовність до PostgreSQL та Redis (`backend/app/services/redis_store.py`):**
  - Підтримка `postgresql+asyncpg://...` (санітизація спецсимволів у паролях URL) та опціонального `REDIS_URL` для розподіленого rate limiting і revocation-кешу.
- **Тести (`backend/tests/test_v040_security.py`).**

---

## [0.3.0] - 2026-12-15

### Added
- **Zero-hardcode налаштування інстансу в БД (`backend/app/routers/settings.py`, `backend/app/services/settings.py`, міграція `003_instance_settings`):**
  - Таблиця `instance_settings` і API `GET /api/v1/public-config`, `GET/PUT /api/v1/settings` для керування брендингом (`instance_name`, `public_url`, `org_name`, `contact_email`, `repo_url`) та політиками/лімітами (`default_retention_days`, `key_reveal_hours`, `max_event_body_bytes`, `default_rate_limit_rpm`, `max_events_per_issue`, `retention_interval_hours`) без правок коду.
- **Покращене керування API-ключами:**
  - Редагування ключа (`PATCH /api/v1/projects/{project_id}/keys/{key_id}` — мітка, `allowed_origins`, `rate_limit_rpm`).
  - Ротація ключа в 1 клік (`POST .../rotate`) зі збереженням налаштувань та відкриттям нового 48-годинного вікна перегляду.
- **Мобільний UI та PWA-редизайн:**
  - Адаптивна навігація з мобільним Drawer, виправлене масштабування й центрування на малих екранах.
  - Верхній PWA-банер встановлення з можливістю відкласти («Пізніше»).

---

## [0.2.0] - 2026-12-14

### Added
- **48-годинне вікно перегляду API-ключів (міграція `002_v020_keys_notes`):**
  - Шифрування новоствореного ключа через `Fernet` (`encrypted_key` + `reveal_until`), ендпоінти `GET .../reveal` та дострокове знищення прев'ю `POST .../lock` із `Cache-Control: no-store`.
- **Дашборд та робочі інструменти Issue:**
  - KPI-статистика (`GET /api/v1/issues/stats`), масові операції (`POST /api/v1/issues/bulk`), коментарі/нотатки до Issue (`GET/POST/DELETE /api/v1/issues/{issue_id}/notes`), 24-годинний SVG-графік активності.
  - Кнопка тестової події (`POST /api/v1/projects/{project_id}/test-event`), блок Quickstart-сніпетів, копіювання запиту як cURL і «Звіт для AI».
- **PWA, теми та юридичні сторінки (`backend/app/routers/legal.py`):**
  - 3-режимна тема (`Авто` / `Темна` / `Світла`), Service Worker (`frontend/sw.js`), `manifest.json`, SVG/PNG-іконки (`scripts/generate_icons.py`).
  - Публічні сторінки `/license`, `/privacy`, `/terms` та інформативний футер.
- **Тести (`backend/tests/test_v020_features.py`).**

---

## [0.1.0] - 2026-12-14

### Added
- Базове ядро **TraceBox**: FastAPI + Async SQLAlchemy + Alembic (`001_initial_schema`) + SQLite WAL.
- Моделі `User`, `Project`, `ApiKey`, `Issue`, `Event`.
- Прийом подій `POST /api/v1/ingest`, санітизація секретів (`sanitizer.py`), SHA-256 fingerprinting (`fingerprint.py`), per-key rate limiting, фонова retention-очистка.
- Базові мікро-SDK без залежностей (`sdk/python/tracebox.py`, `sdk/js/tracebox.js`), Docker Compose, `Dockerfile` (non-root UID `10001`), шаблон Nginx (`deploy/nginx.conf.example`) та початковий набір тестів (`pytest`).
