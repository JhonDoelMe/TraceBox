from __future__ import annotations

import html
from urllib.parse import urlparse

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services.settings import get_effective_settings, load_instance_settings

router = APIRouter(tags=["legal"], include_in_schema=False)


def _render_legal_page(title: str, body_html: str, cfg: dict[str, object]) -> HTMLResponse:
    name = html.escape(str(cfg["instance_name"]))
    version = html.escape(str(cfg["version"]))
    org = html.escape(str(cfg["org_name"]))
    email = str(cfg.get("contact_email") or "").strip()
    email_html = (
        f' · <a href="mailto:{html.escape(email)}">{html.escape(email)}</a>'
        if email
        else ""
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="color-scheme" content="dark light" />
  <title>{html.escape(title)} — {name}</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <style>
    :root {{ --bg:#141415; --surface:#19191b; --border:rgba(237,237,237,0.08); --text:#ededed; --muted:#a1a1aa; --accent:#38bdf8; --code-bg:#0f0f10; }}
    @media (prefers-color-scheme: light) {{
      :root {{ --bg:#fafafa; --surface:#ffffff; --border:rgba(24,24,27,0.08); --text:#18181b; --muted:#52525b; --accent:#0284c7; --code-bg:#f4f4f5; }}
    }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,sans-serif; background:var(--bg); color:var(--text); line-height:1.65; padding:20px 14px calc(28px + env(safe-area-inset-bottom, 16px)); -webkit-font-smoothing:antialiased; }}
    .wrap {{ max-width:820px; margin:0 auto; background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:24px; }}
    header {{ display:flex; align-items:center; justify-content:space-between; gap:12px; border-bottom:1px solid var(--border); padding-bottom:16px; margin-bottom:20px; flex-wrap:wrap; }}
    .brand {{ display:flex; align-items:center; gap:10px; font-weight:700; text-decoration:none; color:var(--text); }}
    a {{ color:var(--accent); text-decoration:none; }}
    a:hover {{ text-decoration:underline; }}
    h1 {{ margin:0 0 14px; font-size:1.45rem; letter-spacing:-0.02em; }}
    h2 {{ margin:22px 0 8px; font-size:1.05rem; }}
    pre {{ background:var(--code-bg); border:1px solid var(--border); border-radius:8px; padding:14px; overflow-x:auto; font-size:0.83rem; }}
    code {{ font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:0.88em; }}
    footer {{ margin-top:26px; padding-top:14px; border-top:1px solid var(--border); font-size:0.84rem; color:var(--muted); text-align:center; display:flex; flex-direction:column; gap:8px; align-items:center; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <a class="brand" href="/">
        <img src="/static/icons/logo.svg" alt="{name}" width="28" height="28" />
        <span>{name} v{version}</span>
      </a>
      <a href="/">← Повернутися до панелі</a>
    </header>
    <main>{body_html}</main>
    <footer>
      <div><a href="/license">Ліцензія MIT</a> · <a href="/privacy">Конфіденційність</a> · <a href="/terms">Умови використання</a></div>
      <div>© {org}, 2026{email_html}</div>
    </footer>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html_doc)


@router.get("/license")
async def legal_license(db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    await load_instance_settings(db)
    cfg = get_effective_settings()
    name = html.escape(str(cfg["instance_name"]))
    body = f"""
    <h1>Ліцензія MIT</h1>
    <p>Програмне забезпечення <strong>{name}</strong> розповсюджується за відкритою ліцензією MIT.</p>
    <pre>MIT License

Copyright (c) 2026 MAXI-UA LLC

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.</pre>
    """
    return _render_legal_page("Ліцензія MIT", body, cfg)


@router.get("/privacy")
async def legal_privacy(db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    await load_instance_settings(db)
    cfg = get_effective_settings()
    name = html.escape(str(cfg["instance_name"]))
    org = html.escape(str(cfg["org_name"]))
    reveal_h = int(cfg["key_reveal_hours"])
    retention_d = int(cfg["default_retention_days"])
    email = str(cfg.get("contact_email") or "").strip()
    contact_block = (
        f'<h2>6. Контакти</h2><p>З питань безпеки та обробки даних звертайтеся: <a href="mailto:{html.escape(email)}">{html.escape(email)}</a>.</p>'
        if email
        else ""
    )

    body = f"""
    <h1>Політика конфіденційності та безпеки даних</h1>
    <p><strong>{name}</strong> (v{html.escape(str(cfg["version"]))}) — це автономний self-hosted сервіс діагностики помилок (адміністратор інстансу: <strong>{org}</strong>).</p>
    <h2>1. Які дані обробляються</h2>
    <p>Сервіс приймає технічну телеметрію помилок від підключених застосунків: тип та текст винятку, stack trace, метадані середовища/релізу, breadcrumbs та технічні заголовки HTTP-запиту. Для авторизованих користувачів зберігаються облікові дані (хеш пароля PBKDF2/scrypt), журнал аудиту дій безпеки, нотатки до Issues та опціональні підписки Web Push.</p>
    <h2>2. Автоматичне редагування секретів (Zero-Leak Sanitization)</h2>
    <p>Перед збереженням у базу даних сервіс автоматично рекурсивно замінює на <code>[REDACTED]</code> чутливі поля та патерни: паролі, JWT, <code>Authorization</code>, <code>Cookie</code>, URL-облікові дані, ключі сторонніх API (Telegram, Google, AWS, GitHub, Stripe, OpenAI), PEM-блоки, API-ключі (<code>tbx_*</code>), номери платіжних карток та кастомні правила скраббера.</p>
    <h2>3. Захист API-ключів та VAPID-секретів</h2>
    <p>Для автентифікації зберігається лише криптографічний хеш SHA-256 ключа. Зашифроване (Fernet/AES) прев'ю для зручного копіювання зберігається щонайбільше {reveal_h} год після створення або ротації і автоматично знищується після спливу терміну або ручного блокування. Приватні ключі Web Push VAPID генеруються автоматично та зберігаються в БД у зашифрованому вигляді.</p>
    <h2>4. Web Push, Webhooks та PDF-звіти</h2>
    <p>Підписки Web Push (endpoint, ключі p256dh/auth) використовуються виключно для доставки сповіщень про нові помилки й регресії на обраний браузер або PWA та можуть бути відкликані користувачем у будь-який момент. Вихідні webhooks захищені підписом HMAC-SHA256 та перевіркою SSRF. PDF-звіти генеруються на льоту на сервері й не передаються третім сторонам.</p>
    <h2>5. Термін зберігання (Retention)</h2>
    <p>Кожен проєкт має індивідуальний термін зберігання подій (<code>retention_days</code>, типово {retention_d} днів). Застарілі події автоматично видаляються фоновою задачею. Дані не передаються третім сторонам, окрім явно налаштованих адміністратором інстансу webhooks або браузерного Push-сервісу.</p>
    {contact_block}
    """
    return _render_legal_page("Політика конфіденційності", body, cfg)


@router.get("/terms")
async def legal_terms(db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    await load_instance_settings(db)
    cfg = get_effective_settings()
    name = html.escape(str(cfg["instance_name"]))
    org = html.escape(str(cfg["org_name"]))
    raw_repo = str(cfg.get("repo_url") or "").strip()
    parsed_repo = urlparse(raw_repo)
    repo = raw_repo if parsed_repo.scheme in ("http", "https") and parsed_repo.netloc else ""
    repo_html = (
        f' Вихідний код: <a href="{html.escape(repo)}" target="_blank" rel="noopener">{html.escape(repo)}</a>.'
        if repo
        else ""
    )

    body = f"""
    <h1>Умови використання</h1>
    <p>Використовуючи цей інстанс <strong>{name}</strong> (v{html.escape(str(cfg["version"]))}), ви погоджуєтеся дотримуватися наведених правил експлуатації.</p>
    <h2>1. Доступ та облікові записи</h2>
    <p>Публічна самореєстрація вимкнена. Облікові записи створюються виключно адміністратором системи (ролі <code>admin</code> та <code>member</code>). Користувачі зобов'язані зберігати конфіденційність своїх паролів, активних сесій та API-ключів проєктів.</p>
    <h2>2. Допустиме використання та захист від зловживань</h2>
    <p>Забороняється навмисно надсилати персональні дані платіжних карток, паролі або здійснювати флуд-атаки на ендпоінти прийому подій (діють обмеження <code>rate_limit_rpm</code>, <code>allowed_origins</code>, ліміти розміру тіла запиту та кількості подій на Issue).</p>
    <h2>3. Експорт, резервне копіювання та звіти</h2>
    <p>Адміністратор інстансу несе відповідальність за належне зберігання резервних копій (<code>.zip</code>), згенерованих PDF-звітів, а також за налаштування HTTPS, зворотного проксі та прав доступу до файлу <code>instance.config.json</code>.</p>
    <h2>4. Відмова від гарантій</h2>
    <p>Програмне забезпечення надається «як є» (AS IS) відповідно до умов ліцензії MIT. Адміністратор інстансу самостійно відповідає за безперервність роботи, резервне копіювання бази даних та мережеву безпеку.</p>
    <h2>5. Оператор інстансу</h2>
    <p><strong>{org}</strong>, 2026.{repo_html}</p>
    """
    return _render_legal_page("Умови використання", body, cfg)
