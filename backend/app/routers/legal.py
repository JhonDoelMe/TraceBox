from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.config import get_settings

router = APIRouter(tags=["legal"], include_in_schema=False)


def _render_legal_page(title: str, body_html: str) -> HTMLResponse:
    settings = get_settings()
    html_doc = f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="color-scheme" content="dark light" />
  <title>{title} — TraceBox</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <style>
    :root {{ --bg:#0b1120; --surface:#0f172a; --border:#1e293b; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
    @media (prefers-color-scheme: light) {{
      :root {{ --bg:#f1f5f9; --surface:#ffffff; --border:#e2e8f0; --text:#0f172a; --muted:#64748b; --accent:#0284c7; }}
    }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,sans-serif; background:var(--bg); color:var(--text); line-height:1.65; padding:24px 16px; }}
    .wrap {{ max-width:820px; margin:0 auto; background:var(--surface); border:1px solid var(--border); border-radius:14px; padding:28px; }}
    header {{ display:flex; align-items:center; justify-content:space-between; gap:12px; border-bottom:1px solid var(--border); padding-bottom:16px; margin-bottom:20px; flex-wrap:wrap; }}
    .brand {{ display:flex; align-items:center; gap:10px; font-weight:700; text-decoration:none; color:var(--text); }}
    a {{ color:var(--accent); text-decoration:none; }}
    a:hover {{ text-decoration:underline; }}
    h1 {{ margin:0 0 14px; font-size:1.5rem; }}
    h2 {{ margin:22px 0 8px; font-size:1.08rem; }}
    pre {{ background:rgba(15,23,42,0.5); border:1px solid var(--border); border-radius:8px; padding:14px; overflow-x:auto; font-size:0.84rem; }}
    footer {{ margin-top:26px; padding-top:14px; border-top:1px solid var(--border); font-size:0.85rem; color:var(--muted); display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <a class="brand" href="/">
        <img src="/static/icons/logo.svg" alt="TraceBox" width="28" height="28" />
        <span>TraceBox v{settings.app_version}</span>
      </a>
      <a href="/">← Повернутися до панелі</a>
    </header>
    <main>{body_html}</main>
    <footer>
      <span>© MAXI-UA LLC, 2026</span>
      <span><a href="/license">Ліцензія MIT</a> · <a href="/privacy">Конфіденційність</a> · <a href="/terms">Умови використання</a> · <a href="mailto:maxiuallc@gmail.com">maxiuallc@gmail.com</a></span>
    </footer>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html_doc)


@router.get("/license")
async def legal_license() -> HTMLResponse:
    body = """
    <h1>Ліцензія MIT</h1>
    <p>Програмне забезпечення <strong>TraceBox</strong> розповсюджується за відкритою ліцензією MIT.</p>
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
    return _render_legal_page("Ліцензія MIT", body)


@router.get("/privacy")
async def legal_privacy() -> HTMLResponse:
    body = """
    <h1>Політика конфіденційності та безпеки даних</h1>
    <p><strong>TraceBox</strong> — це автономний self-hosted сервіс діагностики помилок, розроблений <strong>MAXI-UA LLC</strong>.</p>
    <h2>1. Які дані обробляються</h2>
    <p>Сервіс приймає технічну телеметрію помилок від підключених застосунків: тип та текст винятку, stack trace, метадані середовища/релізу, breadcrumbs та технічні заголовки HTTP-запиту.</p>
    <h2>2. Автоматичне редагування секретів (Sanitization)</h2>
    <p>Перед збереженням у базу даних сервіс автоматично рекурсивно замінює на <code>[REDACTED]</code> чутливі поля: паролі, токени, <code>Authorization</code>, <code>Cookie</code>, API-ключі (<code>tbx_*</code>) та секрети.</p>
    <h2>3. Захист API-ключів</h2>
    <p>Для автентифікації зберігається лише криптографічний хеш SHA-256 ключа. Зашифроване (Fernet/AES) прев'ю для зручного копіювання зберігається щонайбільше 48 годин після створення і автоматично знищується після спливу терміну або ручного блокування.</p>
    <h2>4. Термін зберігання (Retention)</h2>
    <p>Кожен проєкт має індивідуальний термін зберігання подій (<code>retention_days</code>, типово 30 днів). Застарілі події автоматично видаляються фоновою задачею. Дані не передаються третім сторонам.</p>
    <h2>5. Контакти</h2>
    <p>З питань безпеки та обробки даних звертайтеся: <a href="mailto:maxiuallc@gmail.com">maxiuallc@gmail.com</a>.</p>
    """
    return _render_legal_page("Політика конфіденційності", body)


@router.get("/terms")
async def legal_terms() -> HTMLResponse:
    body = """
    <h1>Умови використання</h1>
    <p>Використовуючи інстанс <strong>TraceBox</strong>, ви погоджуєтеся дотримуватися наведених правил експлуатації.</p>
    <h2>1. Доступ та облікові записи</h2>
    <p>Публічна самореєстрація вимкнена. Облікові записи створюються виключно адміністратором системи. Користувачі зобов'язані зберігати конфіденційність своїх облікових даних та API-ключів.</p>
    <h2>2. Допустиме використання</h2>
    <p>Забороняється навмисно надсилати персональні дані платіжних карток, паролі або здійснювати флуд-атаки на ендпоінт прийому подій (діють обмеження <code>rate_limit_rpm</code> та <code>allowed_origins</code>).</p>
    <h2>3. Відмова від гарантій</h2>
    <p>Програмне забезпечення надається «як є» (AS IS) відповідно до умов ліцензії MIT. Адміністратор інстансу самостійно відповідає за резервне копіювання бази даних та налаштування мережевої безпеки.</p>
    <h2>4. Авторство</h2>
    <p>Створено <strong>MAXI-UA LLC, 2026</strong>. Вихідний код: <a href="https://github.com/JhonDoelMe/TraceBox" target="_blank" rel="noopener">github.com/JhonDoelMe/TraceBox</a>.</p>
    """
    return _render_legal_page("Умови використання", body)
