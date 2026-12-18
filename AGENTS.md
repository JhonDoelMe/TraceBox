# AGENTS.md — TraceBox Developer & AI Agent Guidelines

## 1. Призначення та архітектурні інваріанти

**TraceBox** (`v0.9.1`) — автономний, універсальний self-hosted багтрекер, незалежний від будь-якого конкретного клієнтського проєкту.

Обов'язкові принципи:
1. **Zero-Hardcode:** У коді та документації репозиторію заборонено жорстко прошивати конкретні продакшн-домени, персональні email-адреси чи шляхи конкретних замовників. Усі параметри брендингу та політик зберігаються в таблиці `instance_settings` і змінюються через UI/API.
2. **Zero-`.env` за замовчуванням:** Додаток має запускатися без `.env` — криптостійкий `SECRET_KEY` генерується в `data/instance.config.json` (`0600`), а перший адміністратор створюється через `/setup`. Змінні оточення є лише опціональним override.
3. **Zero-Dependency SDKs:** `sdk/python/tracebox.py` та `sdk/js/tracebox.js` повинні працювати без сторонніх пакетів (лише Python stdlib / Browser Web APIs) і ніколи не кидати необроблених винятків у хост-додаток.
4. **Безпека за замовчуванням:**
   - Усі секрети в API-відповідях і подіях мають санітизуватися (`[REDACTED]`).
   - Ендпоінти розкриття ключів повертають `Cache-Control: no-store`.
   - Webhooks обов'язково проходять `validate_webhook_url(..., resolve_dns=True)` і надсилаються з `follow_redirects=False`.
   - Схеми БД змінюються лише через версіоновані міграції Alembic (`backend/alembic/versions/`).

---

## 2. Структура репозиторію

- `backend/app/` — FastAPI-додаток (`config.py`, `database.py`, `deps.py`, `main.py`, `models.py`, `schemas.py`, `core/`, `routers/`, `services/`)
- `backend/alembic/` — міграції БД (`001`–`009`)
- `backend/tests/` — тестовий набір `pytest` (64 тести)
- `frontend/` — Vanilla JS + CSS PWA (`index.html`, `js/app.js`, `css/app.css`, `sw.js`, `manifest.json`, `icons/`)
- `sdk/` — клієнтські мікро-SDK (`python/tracebox.py`, `js/tracebox.js`, `node/tracebox-node.js`, `php/tracebox.php`)
- `scripts/` — утиліти збірки (`build_install_zip.py`, `generate_icons.py`)
- `deploy/` — шаблон конфігурації Reverse Proxy (`nginx.conf.example`)
- `docs/` — архітектура, API, SDK та інструкції розгортання

---

## 3. Обов'язкова локальна валідація перед комітом

```bash
cd backend
pip install -r requirements-dev.txt
pytest -v
```

При зміні моделей або міграцій додатково перевіряйте round-trip Alembic на тимчасовій SQLite БД:

```bash
alembic upgrade head && alembic downgrade base && alembic upgrade head
```

При піднятті версії синхронно оновлюйте:
- `backend/app/config.py` (`app_version`)
- `backend/app/services/webhooks.py` (`User-Agent`)
- `frontend/sw.js` (`CACHE_NAME`)
- `sdk/python/tracebox.py`, `sdk/node/tracebox-node.js`, `sdk/php/tracebox.php` (`User-Agent`)
- `CHANGELOG.md`, `README.md`, `AGENTS.md` та відповідні файли в `docs/`

---

## 4. Правило Git-пушу (Multi-Remote Push to `main`) та ліміти GitLab

По завершенню задачі комітьте зміни та пуште їх у гілку `main` у **всі три віддалені репозиторії**:
- `origin` (`git push origin HEAD:main`)
- `gitlab` (`git push gitlab HEAD:main`)
- `codeberg` (`git push codeberg HEAD:main`)

Регламент щодо лімітів GitLab:
1. **Консолідація пушів:** Один пуш після повної локальної перевірки (`pytest`, відсутність секретів, узгодженість версій). Без частих мікро-пушів.
2. **Без тимчасових віддалених гілок** на `gitlab`.
3. **Cooldown:** При HTTP 429 від GitLab витримати паузу не менше 60 секунд перед повтором.
