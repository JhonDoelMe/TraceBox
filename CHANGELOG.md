# Changelog

Усі суттєві зміни проєкту **TraceBox** фіксуються в цьому файлі.  
Формат базується на [Keep a Changelog](https://keepachangelog.com/uk/1.1.0/), версіонування — [Semantic Versioning](https://semver.org/).

---

## [0.9.2] - 2026-12-18

### Security & Production Hardening
- **Оновлення залежностей та закриття 9 CVE (`backend/requirements.txt`):** `cryptography>=50.0.0,<52.0.0` (`51.0.1`, виправлено `PYSEC-2026-3552`, `PYSEC-2026-3553`, `PYSEC-2026-3554`, `GHSA-537c-gmf6-5ccf`) і `pytest>=9.0.3,<10.0.0` (`9.2.0`, виправлено `PYSEC-2026-1845`).
- **Розділення prod та dev-залежностей (`backend/requirements-dev.txt`):** тестові пакети (`pytest`, `pytest-asyncio`) винесено з продакшн `requirements.txt`, щоб образ контейнера залишався мінімальним.
- **Multi-stage `Dockerfile`:** виділено етап `builder` (`/opt/venv`) та компактний non-root `runtime` (`appuser`, `HEALTHCHECK`, DejaVu-шрифти).

### Added & Improved — Quality Gates, CI & Observability
- **GitHub Actions CI (`.github/workflows/ci.yml`):** додано автоматичний пайплайн (`permissions: contents: read`, `ruff` критичні правила `F401,F821,F811,ASYNC230,S110,S112`, `pip-audit`, Alembic round-trip на тимчасовій SQLite БД, `pytest`, `node --check`, перевірка секретних файлів).
- **Observability Redis-fallback (`S110`):** тихі `except Exception: pass` у `auth_security.py`, `notifications.py`, `rate_limiter.py` та `redis_store.py` замінено на `logger.debug(...)`; у Python SDK 2 точки позначено `# noqa: S110` (інваріант Zero-Exception).
- **Чисті тести без попереджень:** оновлено `pytest-asyncio>=1.0.0,<2.0.0` (`1.5.0`) та задано `asyncio_default_fixture_loop_scope = "function"` у `backend/pyproject.toml` (**64/64 passed, 0 warnings**).
- **Синхронізація версій і документації:** прибрано невикористаний імпорт `datetime` у `deps.py` (`F401`), оновлено `AGENTS.md`, `README.md`, `frontend/index.html`, `frontend/sw.js`, `webhooks.py` та всі 3 SDK User-Agent (`python`, `node`, `php`) до **`0.9.2`**.

---

## [0.9.1] - 2026-12-18

### Added — Multi-Tenant Self-Service, Bulk AI Markdown Report & SPA Navigation
- **Zero-Trust Multi-Tenant воркспейси (`projects.owner_id`, міграція `009_v091_project_owner`):**
  - Нові користувачі (локальна реєстрація та Google OAuth) за замовчуванням отримують `all_projects_access = False` і не бачать чужих проєктів доки адміністратор явно не додасть їх у команду.
  - Кожен автентифікований користувач може самостійно створювати власні проєкти (`owner_id = user.id`) і повноцінно керувати ними: генерувати/ротувати/відкликати API-ключі, відправляти тестові події, налаштовувати вебхуки та тріажити помилки у власних проєктах, зберігаючи сувору ізоляцію чужих проєктів (`403`).
- **Масовий «Звіт для ШІ» у компактному Markdown (`POST /api/v1/issues/ai-report`, `GET /api/v1/reports/ai-markdown`):**
  - Панель масових дій (`#bulkBar`) тепер доступна одразу при наявності помилок у списку з чекбоксом **«Вибрати все»** та кнопкою **«Звіт для ШІ»**; аналогічна кнопка **«Звіт для ШІ (.md)»** додана на вкладці **«Звіти»**.
  - Автоматична кластеризація схожих інцидентів (наприклад, серійні мережеві обриви `Load failed` з одного пристрою згортаються в один блок зі списком `#ID` та URL), обрізання шумних HTTP-заголовків (`cf-*`, `accept-encoding` тощо), фокус на `in_app` стектрейсах, останніх 5 `breadcrumbs` та нотатках команди.
  - Модальне вікно прев’ю з лічильником символів та орієнтовних токенів, перемикачем кластеризації в реальному часі, копіюванням у буфер і завантаженням `.md` файлу.
- **Інтерактивна SPA-навігація «Назад / Вперед» (HTML5 History API):**
  - Переходи між вкладками (`#issues`, `#projects`, `#reports`, `#settings/<підвкладка>`, `#profile`) та відкриття картки помилки (`#issue-<id>`) синхронізуються через `history.pushState` / `popstate`, тож системна/браузерна кнопка «Назад» повертає на попередній екран замість закриття вкладки.

### Fixed & Improved — UI/UX, Ukrainian Localization & PDF Reports
- **Google-аватари та CSP (`backend/app/main.py`, `frontend/js/app.js`):** розширено `img-src` у CSP (`https://*.googleusercontent.com`), додано fallback на ініціали при помилці завантаження фото та нормалізовано розміри чекбоксів у керуванні доступами команди (`16x16px` pill).
- **Повна українська локалізація інтерфейсу та форм:** замінено залишкові англійські мітки (`Користувач` / `Учасник` / `Адмін`, `Сервер` / `Браузер`, `зап/хв`, `Дозволені домени`, `Звіт для ШІ`), додано чіткі підписи `<label>` до всіх 4 полів форми «Новий проєкт».
- **PDF-звіт (`backend/app/services/reports.py`):** виправлено перенесення рядків у секції «2. Розподіл подій за рівнями, проєктами та релізами» (`new_x=XPos.LMARGIN, new_y=YPos.NEXT`) та доперекладено заголовки таблиці.
- **Тести та збірка:** додано регресійні тести (`test_ai_report.py`, оновлено `test_team_and_oauth.py` та `test_api_admin_and_issues.py`, разом **64/64 passed**), оновлено кеш Service Worker (`tracebox-v0.9.1`) і пакет `tracebox-v0.9.1-install.zip`.

---

## [0.9.0] - 2026-12-17

### Added — Registration, Google OAuth 2.0 & Team Access Management
- **Ручна самореєстрація (`POST /api/v1/auth/register`):** реєстрація з логіном, email, іменем і паролем (керується перемикачем `allow_self_registration` у Налаштуваннях). Усі нові користувачі автоматично створюються в ролі `user` (підвищення до `member`/`admin` лише за рішенням адміністратора).
- **Google OAuth 2.0 (`GET /auth/google/start`, `callback`, `POST /auth/google/unlink`, `POST /auth/set-password`):** вхід та автореєстрація в ролі `user`, прив’язка/відв’язка Google у Профілі, встановлення локального пароля, шифроване збереження `google_client_secret` у БД (Zero-`.env`).
- **Керування командою та доступами по проєктах (`project_members`, міграція `008_v090_team_google_oauth`):**
  - 3-рівнева модель ролей: `admin` (повний доступ + команда + налаштування), `member` (вирішення/ігнор помилок + нотатки + звіти), `user` (перегляд помилок і звітів + нотатки без зміни статусів).
  - Вкладка **«Команда»** в адмінці: статистика учасників, вибір ролі (`user` / `member` / `admin`), перемикач `Усі проєкти` або вибірковий доступ до конкретних проєктів, індикатори `Google` / `Локальний`.

## [0.8.4] - 2026-12-17

### UI/UX & Light/Dark Theme Polish
- **Сувора ізоляція тем (`frontend/css/app.css`):**
  - Додано `color-scheme: dark` на `:root, :root[data-theme="dark"]` і `color-scheme: light` на `:root[data-theme="light"]`, що виправляє чорні нативні чекбокси, темні скролбари та нативні поля у світлій темі.
  - Виправлено контрастність світлої теми (WCAG AA/AAA): білий текст на `.btn-primary`, `.btn-pwa-install`, `.btn-success`, читабельні light-оверрайди для `.btn-danger`, `.badge-warning`, `.badge-error`, `.badge-info`, `.badge-resolved`, `.badge-regression`, `.alert-error` та KPI-індикаторів.
  - Покращено візуальну ієрархію сегментованого перемикача `.status-pills` / `.pill.active` у світлій темі та пом'якшено тіні `.notif-panel`, `.toast`, `.mobile-drawer`.
- **Шапка, іконографіка та мобільна адаптивність (`frontend/css/app.css`, `index.html`, `js/app.js`):**
  - Уніфіковано висоту елементів шапки (`.user-pill` `36px`, `border-radius: 8px`) та додано проміжний брейкпоінт `@media (max-width: 1100px)` для ноутбуків.
  - Замінено залишкові OS-емодзі у картках API-ключів, вебхуків, футері та діях на уніфіковані SVG-іконки `.ui-icon`.
  - Додано динамічний відступ `#notifPanel` нижче `.app-header` при відкритому PWA-банері.

---

## [0.8.3] - 2026-12-16

### Reliability & SDK Integration
- **Детермінована агрегація рівня серйозності Issue (`backend/app/services/ingest.py`):**
  - Впроваджено `SEVERITY_RANK` (`debug < info < warning < error < fatal`) у `_upsert_issue()`: активні Issue (`open`/`ignored`) автоматично підвищують `Issue.level` при надходженні більш серйозної події та не понижуються випадковими менш критичними подіями.
  - Ескалація активного Issue з рівня нижче `error` до `error`/`fatal` автоматично запускає сповіщення (`notify_issue_event`), тоді як регресія з `resolved` встановлює рівень нової події. Повторна доставка того самого `event_id` залишається строго ідемпотентною (без повторних сповіщень і вебхуків).
- **Оновлення офіційних Zero-Dependency SDK (`sdk/python/tracebox.py`, `sdk/js/tracebox.js`):**
  - Python SDK: додано `TraceBoxLoggingHandler` + `install_logging()` (`WARNING`/`ERROR`/`CRITICAL`/`logger.exception` із захистом від рекурсії, дедуплікацією з ASGI middleware та нормалізованим log-template fingerprint), буфер раннього старту (`enable_early_buffering()`), `contextvars` (`request_id`, `bind_context()`), `Retry-After` при HTTP `429`, метрики `get_stats()` та гарантований `flush()`/`close()`.
  - Browser JS SDK: додано опціональний перехват `console.warn`/`console.error`, безпечний моніторинг `fetch` (HTTP `>=500` та мережеві збої без шуму на штатні `4xx`), `captureApiError()`, обмеження розміру payload, `AbortController` timeout + retry, `keepalive: true` / опціональний `beaconUrl`, без зберігання ключів у `localStorage`.
- **Тести та пакет (`backend/tests/test_v083_severity_aggregation.py`, `dist/tracebox-v0.8.3-install.zip`):**
  - Додано регресійні тести агрегації severity та життєвого циклу регресій (**61/61 passed, 0 warnings**).

---

## [0.8.2] - 2026-12-16

### Security & Reliability (Production Hardening Audit)
- **HIGH-01 — Потокове обмеження HTTP body та захист від decompression bombs (`backend/app/services/http_limits.py`, `routers/ingest.py`, `routers/sentry.py`):**
  - Замінено `request.body()` на потокове `read_body_limited()`: миттєве відхилення при перевищенні `Content-Length`, переривання chunked-потоку при перевищенні ліміту (захист від підміни `Content-Length`), відхилення ланцюгових `Content-Encoding` (`415`) та інкрементальна обмежена декомпресія `gzip`/`deflate`.
- **HIGH-02 — Атомарна ініціалізація першого адміністратора (`backend/app/services/bootstrap.py`, `routers/setup.py`):**
  - Впроваджено `create_initial_admin_atomic()` із первинним ключем-вартовим `_initial_admin_initialized` у `instance_settings`, `BEGIN IMMEDIATE` (SQLite) та `pg_advisory_xact_lock` (PostgreSQL). Виключено race condition при паралельних запитах на `/api/v1/setup/complete` і багатоворкерному старті; `bcrypt` виконується поза транзакційним блокуванням.
- **MEDIUM-01 — Захист від SSRF і DNS Rebinding (`backend/app/services/webhooks.py`, `routers/notifications.py`, `services/notifications.py`):**
  - Реалізовано `_PinnedIPNetworkBackend` (`httpcore.AnyIOBackend`), що закріплює TCP-з'єднання за перевіреним IP із первинного DNS-резолву (без повторного DNS-запиту) зі збереженням `Host`, TLS SNI та перевірки сертифіката; додано блокування `not ip.is_global`, CGNAT, IPv4-mapped IPv6 (`::ffff:*`), 6to4/Teredo та змішаних DNS-відповідей; додано SSRF-перевірку Web Push `endpoint`.
- **Ідемпотентність подій та конкурентність (`backend/app/services/ingest.py`):**
  - Повторна доставка події з тим самим `event_id` повертає `202` (`status: "duplicate"`) без `HTTP 500` та без подвійного інкременту `events_count`, із міжпроєктною ізоляцією.
  - Конкурентний `_upsert_issue` використовує `SAVEPOINT` (`begin_nested`) та атомарний SQL-інкремент `Issue.events_count + 1`.
- **Надійність Webhooks і фонових задач (`services/webhooks.py`, `services/notifications.py`, `main.py`):**
  - Додано 3 спроби доставки webhook з експоненційним backoff на `429`/`5xx`/мережевих збоях, стабільний заголовок `X-TraceBox-Delivery`, утримання сильних посилань на фонові задачі та graceful shutdown drain у `lifespan`.
- **XSS, CSRF, Proxy та Auth Hardening (`schemas.py`, `main.py`, `routers/auth.py`, `deps.py`, `services/security.py`, `routers/legal.py`, `routers/public_hub.py`):**
  - Валідація `http://`/`https://` для `public_url` і `repo_url` на всіх шарах; обмеження довіри до `X-Forwarded-Host`/`X-Forwarded-Proto` через `trusted_proxies` + `Referer`-перевірка CSRF; constant-time dummy bcrypt при невідомому логіні; мікросекундний `iat_us` для миттєвого повторного входу після `logout-all`.
- **Продуктивність, БД, SDK, Frontend і DevOps:**
  - Замінено завантаження всіх подій у RAM на SQL `GROUP BY` у `services/reports.py` (O(1) RAM, прибрано 11 `fpdf2` deprecation warnings); атомарний Lua-скрипт Redis rate limiter; PostgreSQL `pool_pre_ping`/`pool_size`/`pool_recycle`; `alembic/env.py` підтягує `instance.config.json`; екранування `LIKE` wildcard-символів у пошуку Issues.
  - Оновлено всі 4 SDK (`sdk/python`, `sdk/js`, `sdk/node`, `sdk/php`): ретраї зі збереженням `event_id`, `flush()`/`close()` (Node/Python), UUIDv4 `event_id` у Browser SDK, ланцюжок обробників та строгий TLS у PHP SDK.
  - Frontend: `clearSessionState()` при виході, `safeHttpUrl()`, екранування SVG sparkline, автентифіковане завантаження PDF/ZIP через `fetch` + `Blob`.
  - Docker/Nginx: `HEALTHCHECK /health/ready`, `FORWARDED_ALLOW_IPS`, `cap_drop: [ALL]`, `pids_limit: 128`, `tmpfs`, `X-Forwarded-Host`.
- **Документація та тести:** Додано `AUDIT_REPORT.md`, `SECURITY_REPORT.md`, `FIXES_REPORT.md`, `PRODUCTION_READINESS.md` та 15 регресійних тестів (`backend/tests/test_v082_audit_hardening.py`, разом **59/59 passed, 0 warnings**).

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
