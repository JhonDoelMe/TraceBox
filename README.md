# TraceBox

Легкий, універсальний self-hosted сервіс для відстеження помилок (**FastAPI + SQLite WAL + PWA Web UI**).  
Створений як незалежна альтернатива важкому Sentry: ~60–100 МБ RAM, один Docker-контейнер, нуль зовнішніх БД, жодних жорстко зашитих доменів — усі параметри налаштовуються через веб-інтерфейс або `.env`.

## Можливості
- **Універсальність (Zero-Hardcode):** назва інстансу, публічний URL, організація, email, посилання на репозиторій, строк зберігання подій та вікно перегляду ключів редагуються в **Налаштуваннях** (зберігаються в БД).
- **Мультипроєктність і API-ключі (`tbx_...`):** окремі ключі `server` та `browser` (з `allowed_origins`), rate-limit на ключ, 48-годинне зашифроване вікно перегляду й копіювання, ротація ключа в 1 клік, редагування параметрів і ручне блокування прев'ю.
- **Групування та регресії:** детермінований SHA-256 fingerprinting по стектрейсу або нормалізованому повідомленню; автоматичне перевідкриття `resolved` → `unresolved` з міткою `REGRESSION`.
- **Безпека:** рекурсивне маскування паролів/токенів/кук (`[REDACTED]`), fail-closed перевірка секретів у `APP_ENV=production`, вимкнення `/docs` у production, захист від брутфорсу, створення користувачів виключно адміном.
- **Веб-інтерфейс + PWA:** 3-режимна тема (`Авто` / `Темна` / `Світла`), адаптивна мобільна версія з боковим меню, банер встановлення PWA з опцією «Пізніше», KPI-дашборд, масові дії, нотатки в Issue, 24-годинний SVG-графік, Stack Trace, `Copy as cURL`, «Звіт для AI», Quickstart-сніпети та публічні сторінки `/license`, `/privacy`, `/terms`.
- **Власні мікро-SDK (0 залежностей):** `sdk/python/tracebox.py` та `sdk/js/tracebox.js`.

---

## Деплой на VPS

1. Клонуйте репозиторій:
   ```bash
   git clone <repo-url> /opt/tracebox
   cd /opt/tracebox
   ```
2. Створіть `.env` із `.env.example` і задайте бойові секрети:
   ```bash
   cp .env.example .env
   nano .env
   ```
   Обов'язково для `APP_ENV=production`:
   - `SECRET_KEY` — випадковий рядок від 32 символів (`openssl rand -hex 32`)
   - `ADMIN_USERNAME` та `ADMIN_PASSWORD` (мін. 12 символів)
3. Запустіть контейнер:
   ```bash
   mkdir -p data && sudo chown 10001:10001 data
   docker compose up -d --build
   ```
4. Перевірте локальний хелсчек:
   ```bash
   curl -s http://127.0.0.1:8095/health/ready
   ```
5. Налаштуйте reverse proxy (Nginx / Caddy / Cloudflare) за шаблоном [deploy/nginx.conf.example](deploy/nginx.conf.example).

---

## Підключення мікро-SDK

### Python / FastAPI (`sdk/python/tracebox.py`)
```python
import os
import tracebox

tracebox.init(
    url=os.getenv("TRACEBOX_URL", "https://tracebox.example.com"),
    api_key=os.getenv("TRACEBOX_API_KEY", ""),
    environment="production",
    release="1.0.0",
)
tracebox.install_fastapi(app)
```

### JavaScript / PWA / Capacitor (`sdk/js/tracebox.js`)
```html
<script src="/js/tracebox.js"></script>
<script>
  TraceBox.init({
    url: "https://tracebox.example.com",
    apiKey: "tbx_...",
    environment: "production",
    release: "1.0.0"
  });
</script>
```

---

## Локальна розробка та тести
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux:   source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
pytest -v
uvicorn app.main:app --reload --port 8095
```
