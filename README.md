# TraceBox

Легкий, автономний self-hosted сервіс для відстеження помилок (**FastAPI + SQLite WAL + Vanilla JS**).  
Створений як незалежна альтернатива важкому Sentry: ~60–100 МБ RAM, один Docker-контейнер, нуль зовнішніх БД.

## Можливості
- **Мультипроєктність і API-ключі (`tbx_...`):** окремі ключі для бекенду (`server`) та браузера (`browser` із перевіркою `allowed_origins`), rate-limit на ключ, одноразовий показ ключа (у БД лише SHA-256 хеш).
- **Групування та регресії:** детермінований SHA-256 fingerprinting по стектрейсу або нормалізованому повідомленню; автоматичне перевідкриття `resolved` → `unresolved` з міткою `REGRESSION`.
- **Безпека:** рекурсивне маскування паролів/токенів/кук (`[REDACTED]`), fail-closed перевірка секретів у `APP_ENV=production`, вимкнення `/docs` у production, захист від брутфорсу, реєстрація користувачів виключно адміном.
- **Веб-інтерфейс:** темна/світла автотема, фільтри, 24-годинний SVG-графік, Stack Trace з виділенням `in_app` фреймів, навігація між подіями та кнопка **«📋 Копіювати звіт для AI»**.
- **Автоочищення:** фонове видалення подій старше `retention_days` для кожного проєкту.
- **Власні мікро-SDK (0 залежностей):** `sdk/python/tracebox.py` та `sdk/js/tracebox.js`.

---

## Деплой на VPS (`/opt/tracebox`)

1. Клонуйте репозиторій в окрему папку:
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
   curl -s http://127.0.0.1:8090/health/ready
   ```
5. Підключіть Nginx із [deploy/nginx-fix.sdgen.pp.ua.conf](deploy/nginx-fix.sdgen.pp.ua.conf) та випустіть сертифікат:
   ```bash
   sudo cp deploy/nginx-fix.sdgen.pp.ua.conf /etc/nginx/sites-available/fix.sdgen.pp.ua
   sudo ln -s /etc/nginx/sites-available/fix.sdgen.pp.ua /etc/nginx/sites-enabled/
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot --nginx -d fix.sdgen.pp.ua
   ```

---

## Підключення мікро-SDK

### Python / FastAPI (`sdk/python/tracebox.py`)
Скопіюйте `sdk/python/tracebox.py` у свій проєкт:
```python
import tracebox

tracebox.init(
    url="https://fix.sdgen.pp.ua",
    api_key=os.getenv("TRACEBOX_API_KEY", ""),
    environment="production",
    release="6.6.4",
)
tracebox.install_fastapi(app)
```
Ручна відправка:
```python
try:
    ...
except Exception as exc:
    tracebox.capture_exception(exc, tags={"module": "fuel"})
```

### JavaScript / PWA / Capacitor (`sdk/js/tracebox.js`)
```html
<script src="/js/tracebox.js"></script>
<script>
  TraceBox.init({
    url: "https://fix.sdgen.pp.ua",
    apiKey: "tbx_...",
    environment: "production",
    release: "6.6.4"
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
uvicorn app.main:app --reload --port 8090
```
