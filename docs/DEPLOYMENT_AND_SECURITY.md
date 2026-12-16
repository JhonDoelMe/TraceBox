# Розгортання, конфігурація та безпека TraceBox (`v0.8.1`)

---

## 1. Варіанти розгортання

### Варіант A — Docker Compose (Zero-`.env`, рекомендовано)

1. Клонуйте репозиторій та підготуйте каталог даних для non-root користувача контейнера (`UID 10001`):

```bash
git clone <repo-url> /opt/tracebox
cd /opt/tracebox
mkdir -p data && sudo chown 10001:10001 data
docker compose up -d --build
```

2. Перевірте здоров'я сервісу:

```bash
curl -s http://127.0.0.1:8095/health/live
curl -s http://127.0.0.1:8095/health/ready
```

3. Налаштуйте HTTPS Reverse Proxy (Nginx / Caddy) за шаблоном [deploy/nginx.conf.example](../deploy/nginx.conf.example).
4. Відкрийте ваш домен у браузері та пройдіть одноразовий **Web Setup Wizard (`/setup`)**.

### Варіант B — Автономний пакет `install.zip` (без Docker)

Збірка архіву:

```bash
python scripts/build_install_zip.py
# Результат: dist/tracebox-v0.8.1-install.zip + dist/tracebox-v0.8.1-install.zip.sha256
```

На цільовій машині (потрібен Python 3.11+):
- Розпакуйте архів і перевірте `sha256sum -c tracebox-v0.8.1-install.zip.sha256`.
- Запустіть `./start.sh` (Linux/macOS) або `.\start.ps1` (Windows) — скрипт автоматично створить `.venv`, встановить залежності, виконає міграції `alembic upgrade head` і запустить `uvicorn`.

### Варіант C — Масштабування з PostgreSQL та Redis

За замовчуванням TraceBox використовує **SQLite WAL** (`data/tracebox.db`) та локальний in-memory rate limiter — цього достатньо для десятків проєктів на одному VPS.

Для високого навантаження або кількох реплік задайте `DATABASE_URL` та `REDIS_URL` (через `data/instance.config.json` або змінні оточення):

```env
APP_ENV=production
DATABASE_URL=postgresql+asyncpg://tracebox:STRONG_PASSWORD@postgres:5432/tracebox
REDIS_URL=redis://redis:6379/1
```

> **Примітка:** `Settings._sanitize_database_url` автоматично URL-екранує спецсимволи (наприклад `@`) у паролях PostgreSQL.

---

## 2. Конфігурація: БД (`instance_settings`) проти `.env`

### Параметри в БД (редагуються на льоту в Адмін-панелі → Налаштування)

| Ключ | Діапазон / формат | За замовчуванням | Опис |
|---|---|---|---|
| `instance_name` | рядок | `TraceBox` | Відображувана назва сервісу |
| `public_url` | URL | `""` | Публічний базовий URL для генерації Sentry DSN та сніпетів |
| `org_name` | рядок | `TraceBox Self-Hosted` | Назва організації у футері та юридичних документах |
| `contact_email` | email | `""` | Контактна пошта в юридичних документах |
| `repo_url` | URL | `""` | Посилання на репозиторій у футері |
| `default_retention_days` | `1`–`365` | `30` | Термін зберігання подій за замовчуванням (дні) |
| `key_reveal_hours` | `1`–`168` | `48` | Вікно перегляду нового/ротованого API-ключа (години) |
| `max_event_body_bytes` | `4096`–`2097152` | `262144` (256 КБ) | Максимальний розмір події (у т.ч. після gzip-розпакування) |
| `default_rate_limit_rpm` | `1`–`10000` | `120` | Ліміт запитів на хвилину для нового API-ключа |
| `max_events_per_issue` | `10`–`10000` | `500` | Анти-DoS ліміт збережених сирих подій на одне Issue |
| `retention_interval_hours` | `1`–`168` | `6` | Періодичність фонового очищення БД |

### Опціональні змінні оточення (для інфраструктурного рівня)

| Змінна | За замовчуванням | Призначення |
|---|---|---|
| `APP_ENV` | `development` (`production` у Docker) | Режим середовища; у `production` вмикає суворі перевірки безпеки та вимикає `/docs`. |
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / `8095` | Адреса та порт прослуховування. |
| `SECRET_KEY` | автогенерація в `data/instance.config.json` | Секрет підпису JWT і виведення ключа Fernet (`>= 32` символи в production). |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/tracebox.db` | Рядок підключення до SQLite або PostgreSQL (`asyncpg`). |
| `REDIS_URL` | `""` | Опціональний Redis для rate limiting та кешу відкликаних JWT. |
| `TRUSTED_PROXIES` | `127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8,192.168.0.0/16` | Підмережі Reverse Proxy, яким дозволено передавати `X-Forwarded-For` / `X-Real-IP`. |
| `UI_ALLOWED_ORIGINS` | `""` | Додаткові дозволені Origins для Web UI (через кому). |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / не задано | Лише для headless-ініціалізації без Web Setup Wizard (`>= 12` символів у production). |

---

## 3. Резервне копіювання та відновлення

### Створення бекапу (SQLite)
- Через Web UI: **Система → Завантажити бекап БД** (`GET /api/v1/system/backup`).
- Бекап виконується через онлайн SQLite Backup API (безпечно для режиму WAL без зупинки контейнера) та пакується в `.zip` разом із файлом контрольної суми `SHA256SUMS.txt`.
- **Важливо:** окремо зберігайте `data/instance.config.json` (містить `SECRET_KEY`, необхідний для розшифрування секретів Webhook та 48-годинних прев'ю ключів).

### Відновлення
1. Зупиніть сервіс (`docker compose down`).
2. Перевірте `SHA256SUMS.txt`, замініть `data/tracebox.db` (видаліть старі файли `-wal`/`-shm`), переконайтесь у правах `chown 10001:10001 data/tracebox.db`.
3. Запустіть сервіс (`docker compose up -d`) — міграції перевіряться автоматично.

---

## 4. Модель безпеки

| Вектор ризику | Реалізований захист у TraceBox |
|---|---|
| **Брутфорс логіна** | Dual-Key Lockout у БД (`login_attempts`): 10 невдалих спроб за `(IP, username)` або 20 спроб на акаунт за 15 хв → блокування на 15 хв (`429`). |
| **Компрометація JWT після виходу** | Серверне відкликання за `jti` (`revoked_tokens` + Redis) при `logout` і зміні пароля. |
| **Витік API-ключів у БД** | Зберігається SHA-256 хеш ключа (`key_hash`); тимчасове прев'ю зашифроване `Fernet`, має TTL (`key_reveal_hours`), підтримує ручне знищення (`lock`) і повертається з `Cache-Control: no-store`. |
| **Витік секретів у стектрейсах** | Рекурсивний `sanitizer.py` маскує паролі, токени, cookie, `Authorization`, API-ключі та PII на `[REDACTED]` до запису в БД. |
| **SSRF через Webhooks** | `validate_webhook_url` перевіряє схему, блокує локальні домени та приватні/loopback/link-local/metadata IP як напряму, так і після DNS-резолву; HTTP-клієнт працює з `follow_redirects=False`. |
| **Zip-bomb / DoS на Ingest** | Поблочна декомпресія `gzip`/`deflate` з жорстким порогом `max_event_body_bytes`, per-key rate limiting (`rate_limit_rpm`), обрізання подій понад `max_events_per_issue`. |
| **XSS / Clickjacking / CSRF** | `Content-Security-Policy`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, Origin-перевірка для мутуючих запитів Web UI. |
| **Ескалація привілеїв у контейнері** | `Dockerfile` запускає процес під непривілейованим користувачем `UID 10001`. |
| **Аудит дій** | Усі критичні операції (логіни, створення/ротація/відкликання ключів, зміна налаштувань, webhooks, бекапи, керування користувачами) пишуться в `audit_logs`. |
