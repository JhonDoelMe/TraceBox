from __future__ import annotations

import hashlib
import html
from dataclasses import dataclass
from pathlib import Path

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.services.security import is_trusted_proxy
from app.services.settings import get_effective_settings, load_instance_settings

router = APIRouter(tags=["public-hub"])

REPO_ROOT = Path(__file__).resolve().parents[3]
# Inside Docker container, WORKDIR is /app/backend -> parents[2] is /app where sdk/, deploy/, etc. live
if not (REPO_ROOT / "sdk").is_dir() and (Path(__file__).resolve().parents[2] / "sdk").is_dir():
    REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class DownloadItem:
    id: str
    title: str
    category: str  # sdk | deploy | dist
    filename: str
    rel_path: str
    media_type: str
    description: str
    badge: str


# Strictly allowlisted static files ONLY — zero user path concatenation, zero path traversal
_STATIC_CATALOG: tuple[DownloadItem, ...] = (
    DownloadItem(
        id="python-sdk",
        title="Python / FastAPI / Django SDK",
        category="sdk",
        filename="tracebox.py",
        rel_path="sdk/python/tracebox.py",
        media_type="text/x-python; charset=utf-8",
        description="1 файл, 0 залежностей. Фонова черга, ASGI middleware для FastAPI, клієнтське маскування секретів.",
        badge="Python 3.10+",
    ),
    DownloadItem(
        id="js-sdk",
        title="Browser / PWA / Capacitor SDK",
        category="sdk",
        filename="tracebox.js",
        rel_path="sdk/js/tracebox.js",
        media_type="application/javascript; charset=utf-8",
        description="1 файл, 0 залежностей. Перехоплення window.onerror, unhandledrejection, breadcrumbs, Zero-Leak scrubbing.",
        badge="Browser / PWA",
    ),
    DownloadItem(
        id="php-sdk",
        title="PHP / WordPress / Laravel SDK",
        category="sdk",
        filename="tracebox.php",
        rel_path="sdk/php/tracebox.php",
        media_type="application/x-httpd-php; charset=utf-8",
        description="1 файл, 0 залежностей. Exception/Error/Shutdown перехоплювачі, cURL або stream fallback, клієнтський скраббер.",
        badge="PHP 8.0+",
    ),
    DownloadItem(
        id="node-sdk",
        title="Node.js / Express / Fastify SDK",
        category="sdk",
        filename="tracebox-node.js",
        rel_path="sdk/node/tracebox-node.js",
        media_type="application/javascript; charset=utf-8",
        description="1 файл, 0 залежностей. Express error middleware, unhandledRejection/uncaughtExceptionMonitor, клієнтський скраббер.",
        badge="Node 18+",
    ),
    DownloadItem(
        id="docker-compose",
        title="Docker Compose (Zero-.env)",
        category="deploy",
        filename="docker-compose.yml",
        rel_path="docker-compose.yml",
        media_type="text/yaml; charset=utf-8",
        description="Готова конфігурація для запуску власного автономного сервера TraceBox у Docker.",
        badge="Docker",
    ),
    DownloadItem(
        id="nginx-example",
        title="Шаблон Nginx Reverse Proxy",
        category="deploy",
        filename="nginx.conf.example",
        rel_path="deploy/nginx.conf.example",
        media_type="text/plain; charset=utf-8",
        description="Конфігурація HTTPS Reverse Proxy із TLS, gzip, заголовками безпеки та проксуванням X-Forwarded-*.",
        badge="Nginx",
    ),
)

_STATIC_BY_ID: dict[str, DownloadItem] = {item.id: item for item in _STATIC_CATALOG}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_latest_server_zip() -> tuple[Path | None, Path | None]:
    dist_dir = REPO_ROOT / "dist"
    if not dist_dir.is_dir():
        return None, None
    zips = sorted(dist_dir.glob("tracebox-v*-install.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not zips:
        return None, None
    latest = zips[0]
    sha = Path(str(latest) + ".sha256")
    return latest, (sha if sha.is_file() else None)


def _safe_http_href(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    parsed = urlparse(val)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return val


def _resolve_base_url(request: Request, cfg: dict[str, object]) -> str:
    pub = _safe_http_href(str(cfg.get("public_url") or "")).rstrip("/")
    if pub:
        return pub
    settings = get_settings()
    peer_ip = request.client.host if request.client else ""
    if is_trusted_proxy(peer_ip, settings.trusted_proxies):
        scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip().lower()
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "tracebox.example.com").split(",")[0].strip()
    else:
        scheme = (request.url.scheme or "https").strip().lower()
        host = (request.headers.get("host") or "tracebox.example.com").split(",")[0].strip()
    if scheme not in ("http", "https"):
        scheme = "https"
    return f"{scheme}://{host}"


def _build_catalog_entries() -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for item in _STATIC_CATALOG:
        full_path = REPO_ROOT / item.rel_path
        if not full_path.is_file():
            continue
        entries.append(
            {
                "id": item.id,
                "title": item.title,
                "category": item.category,
                "filename": item.filename,
                "badge": item.badge,
                "description": item.description,
                "size_bytes": full_path.stat().st_size,
                "sha256": _file_sha256(full_path),
                "download_url": f"/downloads/file/{item.id}",
            }
        )
    latest_zip, latest_sha = _find_latest_server_zip()
    if latest_zip:
        entries.append(
            {
                "id": "server-zip",
                "title": f"Автономний сервер TraceBox ({latest_zip.name})",
                "category": "dist",
                "filename": latest_zip.name,
                "badge": "Zero-.env ZIP",
                "description": "Повний пакет для запуску без Docker на Linux/macOS/Windows із start.sh та start.ps1.",
                "size_bytes": latest_zip.stat().st_size,
                "sha256": _file_sha256(latest_zip),
                "download_url": "/downloads/file/server-zip",
            }
        )
    if latest_sha:
        entries.append(
            {
                "id": "server-zip-sha256",
                "title": "Контрольна сума SHA-256 (install.zip)",
                "category": "dist",
                "filename": latest_sha.name,
                "badge": "SHA-256",
                "description": "Файл перевірки цілісності дистрибутива install.zip.",
                "size_bytes": latest_sha.stat().st_size,
                "sha256": _file_sha256(latest_sha),
                "download_url": "/downloads/file/server-zip-sha256",
            }
        )
    return entries


def _render_public_shell(title: str, active_nav: str, body_html: str, cfg: dict[str, object]) -> HTMLResponse:
    name = html.escape(str(cfg["instance_name"]))
    version = html.escape(str(cfg["version"]))
    org = html.escape(str(cfg["org_name"]))
    email = str(cfg.get("contact_email") or "").strip()
    repo_url = _safe_http_href(str(cfg.get("repo_url") or ""))
    email_html = f' · <a href="mailto:{html.escape(email)}">{html.escape(email)}</a>' if email else ""
    repo_html = f' · <a href="{html.escape(repo_url)}" target="_blank" rel="noopener">Репозиторій</a>' if repo_url else ""

    dl_cls = "nav-pill active" if active_nav == "downloads" else "nav-pill"
    gd_cls = "nav-pill active" if active_nav == "guides" else "nav-pill"

    doc = f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="color-scheme" content="dark light" />
  <title>{html.escape(title)} — {name}</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <style>
    :root {{ --bg:#141415; --surface:#19191b; --surface2:#232325; --border:rgba(237,237,237,0.08); --border-strong:rgba(237,237,237,0.14); --text:#ededed; --muted:#a1a1aa; --accent:#38bdf8; --accent-ink:#0b1120; --ok:#10b981; --code-bg:#0f0f10; }}
    @media (prefers-color-scheme: light) {{
      :root {{ --bg:#fafafa; --surface:#ffffff; --surface2:#f4f4f5; --border:rgba(24,24,27,0.08); --border-strong:rgba(24,24,27,0.14); --text:#18181b; --muted:#52525b; --accent:#0284c7; --accent-ink:#ffffff; --ok:#16a34a; --code-bg:#f4f4f5; }}
    }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,sans-serif; background:var(--bg); color:var(--text); line-height:1.6; padding:18px 14px calc(32px + env(safe-area-inset-bottom, 16px)); -webkit-font-smoothing:antialiased; }}
    .wrap {{ max-width:980px; margin:0 auto; }}
    header {{ display:flex; align-items:center; justify-content:space-between; gap:12px; background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:14px 18px; margin-bottom:18px; flex-wrap:wrap; }}
    .brand {{ display:flex; align-items:center; gap:10px; font-weight:700; text-decoration:none; color:var(--text); }}
    .ver {{ font-size:0.75rem; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; padding:2px 8px; border-radius:999px; background:var(--surface2); border:1px solid var(--border); color:var(--muted); font-weight:600; }}
    .nav {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }}
    .nav-pill {{ padding:6px 12px; border-radius:8px; text-decoration:none; color:var(--text); font-size:0.88rem; border:1px solid transparent; transition:background 150ms cubic-bezier(0.22,1,0.36,1), border-color 150ms cubic-bezier(0.22,1,0.36,1); }}
    .nav-pill:hover {{ background:var(--surface2); }}
    .nav-pill.active {{ background:var(--surface2); border-color:var(--border-strong); color:var(--accent); font-weight:600; }}
    .card {{ background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:20px; margin-bottom:16px; }}
    .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(290px, 1fr)); gap:14px; }}
    .item {{ background:var(--surface2); border:1px solid var(--border); border-radius:10px; padding:16px; display:flex; flex-direction:column; gap:10px; }}
    .item-top {{ display:flex; align-items:center; justify-content:space-between; gap:8px; }}
    .badge {{ font-size:0.74rem; padding:2px 8px; border-radius:999px; background:rgba(56,189,248,0.14); color:var(--accent); font-weight:600; white-space:nowrap; }}
    .muted {{ color:var(--muted); font-size:0.88rem; }}
    .hash {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:0.75rem; color:var(--muted); word-break:break-all; background:var(--surface); padding:6px 8px; border-radius:6px; border:1px solid var(--border); }}
    .btn {{ display:inline-flex; align-items:center; justify-content:center; gap:6px; padding:8px 14px; border-radius:8px; font-size:0.88rem; font-weight:600; text-decoration:none; cursor:pointer; border:1px solid var(--border-strong); background:var(--surface); color:var(--text); transition:background 150ms cubic-bezier(0.22,1,0.36,1); }}
    .btn-primary {{ background:var(--accent); color:var(--accent-ink); border-color:transparent; box-shadow:inset 0 1px 0 rgba(255,255,255,0.2); }}
    .btn-primary:hover {{ filter:brightness(1.06); }}
    .btn-sm {{ padding:5px 10px; font-size:0.8rem; }}
    .tabs {{ display:flex; gap:6px; flex-wrap:wrap; margin-bottom:14px; }}
    .tab-btn {{ padding:7px 12px; border-radius:8px; border:1px solid var(--border); background:var(--surface2); color:var(--text); cursor:pointer; font-size:0.86rem; font-weight:500; }}
    .tab-btn.active {{ border-color:var(--accent); color:var(--accent); background:rgba(56,189,248,0.12); font-weight:600; }}
    .guide-panel {{ display:none; }}
    .guide-panel.active {{ display:block; }}
    pre {{ background:var(--code-bg); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:14px; overflow-x:auto; font-size:0.83rem; line-height:1.5; position:relative; }}
    code {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; }}
    h1 {{ margin:0 0 8px; font-size:1.45rem; letter-spacing:-0.02em; }}
    h2 {{ margin:0 0 12px; font-size:1.12rem; }}
    h3 {{ margin:14px 0 8px; font-size:0.98rem; }}
    a {{ color:var(--accent); }}
    footer {{ margin-top:24px; text-align:center; font-size:0.84rem; color:var(--muted); display:flex; flex-direction:column; gap:6px; }}
    .code-head {{ display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:6px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <a class="brand" href="/">
        <img src="/static/icons/logo.svg" alt="{name}" width="28" height="28" />
        <span>{name}</span>
        <span class="ver">v{version}</span>
      </a>
      <nav class="nav">
        <a class="{dl_cls}" href="/downloads">Плагіни та Завантаження</a>
        <a class="{gd_cls}" href="/guides">Інструкції</a>
        <a class="nav-pill" href="/">← Панель керування</a>
      </nav>
    </header>
    {body_html}
    <footer>
      <div><a href="/downloads">Завантаження</a> · <a href="/guides">Інструкції</a> · <a href="/license">Ліцензія MIT</a> · <a href="/privacy">Конфіденційність</a> · <a href="/terms">Умови використання</a>{repo_html}</div>
      <div>© {org}, 2026{email_html}</div>
    </footer>
  </div>
  <script>
    function copyCode(id, btn) {{
      var el = document.getElementById(id);
      if (!el) return;
      navigator.clipboard.writeText(el.innerText).then(function() {{
        var prev = btn.textContent;
        btn.textContent = "✓ Скопійовано";
        setTimeout(function() {{ btn.textContent = prev; }}, 1500);
      }});
    }}
    document.querySelectorAll("[data-guide-tab]").forEach(function(btn) {{
      btn.addEventListener("click", function() {{
        var target = btn.getAttribute("data-guide-tab");
        document.querySelectorAll("[data-guide-tab]").forEach(function(b) {{ b.classList.remove("active"); }});
        document.querySelectorAll(".guide-panel").forEach(function(p) {{ p.classList.remove("active"); }});
        btn.classList.add("active");
        var panel = document.getElementById("guide-" + target);
        if (panel) panel.classList.add("active");
      }});
    }});
  </script>
</body>
</html>"""
    return HTMLResponse(content=doc)


@router.get("/api/v1/downloads/catalog")
async def downloads_catalog() -> dict[str, object]:
    return {"items": _build_catalog_entries()}


@router.get("/sdk/tracebox.js", include_in_schema=False)
async def serve_embeddable_js_sdk() -> Response:
    path = REPO_ROOT / "sdk" / "js" / "tracebox.js"
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="JS SDK not found")
    return Response(
        content=path.read_bytes(),
        media_type="application/javascript; charset=utf-8",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/downloads/file/{file_id}", include_in_schema=False)
async def download_allowlisted_file(file_id: str) -> FileResponse:
    if file_id in _STATIC_BY_ID:
        item = _STATIC_BY_ID[file_id]
        path = REPO_ROOT / item.rel_path
        if not path.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not available")
        return FileResponse(
            path=path,
            filename=item.filename,
            media_type=item.media_type,
            headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"},
        )

    if file_id in ("server-zip", "server-zip-sha256"):
        latest_zip, latest_sha = _find_latest_server_zip()
        target = latest_zip if file_id == "server-zip" else latest_sha
        if target is None or not target.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Distribution archive not built on server")
        media = "application/zip" if file_id == "server-zip" else "text/plain; charset=utf-8"
        return FileResponse(
            path=target,
            filename=target.name,
            media_type=media,
            headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"},
        )

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown download identifier")


@router.get("/downloads", include_in_schema=False)
async def public_downloads_page(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    await load_instance_settings(db)
    cfg = get_effective_settings()
    base_url = _resolve_base_url(request, cfg)
    entries = _build_catalog_entries()

    sdk_cards = []
    deploy_cards = []
    for e in entries:
        size_kb = max(1, round(int(e["size_bytes"]) / 1024, 1))
        card = f"""
        <div class="item">
          <div class="item-top">
            <strong>{html.escape(str(e["title"]))}</strong>
            <span class="badge">{html.escape(str(e["badge"]))}</span>
          </div>
          <div class="muted">{html.escape(str(e["description"]))}</div>
          <div class="hash">SHA-256: {html.escape(str(e["sha256"]))}</div>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:auto;">
            <span class="muted">{html.escape(str(e["filename"]))} · {size_kb} КБ</span>
            <a class="btn btn-primary btn-sm" href="{html.escape(str(e["download_url"]))}">⬇️ Завантажити</a>
          </div>
        </div>"""
        if e["category"] == "sdk":
            sdk_cards.append(card)
        else:
            deploy_cards.append(card)

    cdn_snippet = html.escape(
        f'<script src="{base_url}/sdk/tracebox.js"></script>\n'
        f"<script>\n"
        f"  TraceBox.init({{\n"
        f'    url: "{base_url}",\n'
        f'    apiKey: "tbx_YOUR_BROWSER_KEY",\n'
        f'    environment: "production",\n'
        f'    release: "1.0.0"\n'
        f"  }});\n"
        f"</script>"
    )

    body = f"""
    <div class="card">
      <h1>📦 Плагіни, SDK та Дистрибутиви</h1>
      <p class="muted">Усі клієнтські SDK складаються з <strong>1 файлу без зовнішніх залежностей</strong> і мають вбудований Zero-Leak скраббер секретів ще до відправки подій. Для будь-якої іншої мови також працює офіційний <strong>Sentry SDK</strong>.</p>
      <div class="grid">{''.join(sdk_cards)}</div>
    </div>

    <div class="card">
      <h2>⚡ Пряме підключення JS SDK без копіювання файлу</h2>
      <p class="muted">Ви можете підключити браузерний плагін напряму з цього сервера (CORS увімкнено):</p>
      <div class="code-head">
        <span class="muted">HTML / PWA</span>
        <button class="btn btn-sm" type="button" onclick="copyCode('cdnCode', this)">📋 Копіювати</button>
      </div>
      <pre id="cdnCode"><code>{cdn_snippet}</code></pre>
    </div>

    <div class="card">
      <h2>🐳 Розгортання власного сервера</h2>
      <div class="grid">{''.join(deploy_cards)}</div>
    </div>
    """
    return _render_public_shell("Плагіни та Завантаження", "downloads", body, cfg)


@router.get("/guides", include_in_schema=False)
async def public_guides_page(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    await load_instance_settings(db)
    cfg = get_effective_settings()
    base_url = html.escape(_resolve_base_url(request, cfg))
    host_only = html.escape(_resolve_base_url(request, cfg).replace("https://", "").replace("http://", ""))

    body = f"""
    <div class="card">
      <h1>📘 Інструкції з підключення до будь-якої системи</h1>
      <p class="muted">Оберіть ваш стек. Адресу сервера <code>{base_url}</code> вже підставлено автоматично — вам лишається лише вставити свій API-ключ <code>tbx_...</code> із панелі «Проєкти та ключі».</p>

      <div class="tabs">
        <button type="button" class="tab-btn active" data-guide-tab="python">Python / FastAPI</button>
        <button type="button" class="tab-btn" data-guide-tab="browser">Browser / PWA</button>
        <button type="button" class="tab-btn" data-guide-tab="node">Node.js / Express</button>
        <button type="button" class="tab-btn" data-guide-tab="php">PHP / WordPress</button>
        <button type="button" class="tab-btn" data-guide-tab="sentry">Sentry SDK (усі мови)</button>
        <button type="button" class="tab-btn" data-guide-tab="webhooks">Webhooks (HMAC)</button>
      </div>

      <div id="guide-python" class="guide-panel active">
        <h3>1. Завантажте плагін <a href="/downloads/file/python-sdk">tracebox.py</a> у свій проєкт</h3>
        <div class="code-head"><span class="muted">FastAPI / ASGI</span><button class="btn btn-sm" type="button" onclick="copyCode('g-py', this)">📋 Копіювати</button></div>
        <pre id="g-py"><code>import tracebox
from fastapi import FastAPI

app = FastAPI()

tracebox.init(
    url="{base_url}",
    api_key="tbx_YOUR_SERVER_KEY",
    environment="production",
    release="1.0.0",
    in_app_prefixes=("app/", "src/"),
)
tracebox.install_fastapi(app)

# Ручне логування у try/except:
# tracebox.capture_exception(exc, tags={{"module": "billing"}})</code></pre>
      </div>

      <div id="guide-browser" class="guide-panel">
        <h3>1. Підключіть <a href="/downloads/file/js-sdk">tracebox.js</a> (або напряму з цього сервера)</h3>
        <p class="muted">Обов'язково створіть API-ключ типу <strong>browser</strong>, додайте домен вашого сайту в <code>Allowed Origins</code>, а якщо на сайті є CSP — додайте <code>{base_url}</code> у <code>connect-src</code>.</p>
        <div class="code-head"><span class="muted">HTML / JS / PWA / Capacitor</span><button class="btn btn-sm" type="button" onclick="copyCode('g-js', this)">📋 Копіювати</button></div>
        <pre id="g-js"><code>&lt;script src="{base_url}/sdk/tracebox.js"&gt;&lt;/script&gt;
&lt;script&gt;
  window.TraceBox.init({{
    url: "{base_url}",
    apiKey: "tbx_YOUR_BROWSER_KEY",
    environment: "production",
    release: "1.0.0",
  }});
&lt;/script&gt;</code></pre>
      </div>

      <div id="guide-node" class="guide-panel">
        <h3>1. Завантажте <a href="/downloads/file/node-sdk">tracebox-node.js</a> (0 залежностей, Node 18+)</h3>
        <div class="code-head"><span class="muted">Express / Node.js</span><button class="btn btn-sm" type="button" onclick="copyCode('g-node', this)">📋 Копіювати</button></div>
        <pre id="g-node"><code>const express = require("express");
const tracebox = require("./tracebox-node");

tracebox.init({{
  url: "{base_url}",
  apiKey: "tbx_YOUR_SERVER_KEY",
  environment: "production",
  release: "1.0.0",
}});
tracebox.installGlobalHandlers();

const app = express();
// ... ваші маршрути ...
app.use(tracebox.expressErrorHandler());</code></pre>
      </div>

      <div id="guide-php" class="guide-panel">
        <h3>1. Завантажте <a href="/downloads/file/php-sdk">tracebox.php</a> (PHP 8.0+, WordPress, Laravel, чистий PHP)</h3>
        <p class="muted">Для WordPress достатньо підключити файл у <code>wp-content/mu-plugins/tracebox-loader.php</code>.</p>
        <div class="code-head"><span class="muted">PHP / WordPress</span><button class="btn btn-sm" type="button" onclick="copyCode('g-php', this)">📋 Копіювати</button></div>
        <pre id="g-php"><code>&lt;?php
require_once __DIR__ . '/tracebox.php';

TraceBox::init([
    'url'         =&gt; '{base_url}',
    'api_key'     =&gt; 'tbx_YOUR_SERVER_KEY',
    'environment' =&gt; 'production',
    'release'     =&gt; '1.0.0',
]);
TraceBox::installHandlers();</code></pre>
      </div>

      <div id="guide-sentry" class="guide-panel">
        <h3>Універсальна сумісність із офіційним Sentry SDK (Python, React, Vue, Flutter, Go, Java, .NET)</h3>
        <p class="muted">Замініть <code>1</code> на ID вашого проєкту, а <code>tbx_YOUR_KEY</code> — на ключ із панелі:</p>
        <div class="code-head"><span class="muted">Python / Flutter / JS (Sentry DSN)</span><button class="btn btn-sm" type="button" onclick="copyCode('g-sentry', this)">📋 Копіювати</button></div>
        <pre id="g-sentry"><code># DSN формат:
https://tbx_YOUR_KEY@{host_only}/1

# Приклад Python:
import sentry_sdk
sentry_sdk.init(
    dsn="https://tbx_YOUR_KEY@{host_only}/1",
    environment="production",
    release="1.0.0",
)</code></pre>
      </div>

      <div id="guide-webhooks" class="guide-panel">
        <h3>Перевірка підпису вихідних Webhooks (HMAC-SHA256)</h3>
        <p class="muted">TraceBox підписує кожен POST-запит заголовками <code>X-TraceBox-Event</code>, <code>X-TraceBox-Timestamp</code> та <code>X-TraceBox-Signature: sha256=...</code>.</p>
        <div class="code-head"><span class="muted">Python (перевірка підпису)</span><button class="btn btn-sm" type="button" onclick="copyCode('g-wh', this)">📋 Копіювати</button></div>
        <pre id="g-wh"><code>import hashlib, hmac

def verify(secret: str, timestamp: str, raw_body: bytes, header_sig: str) -&gt; bool:
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        f"{{timestamp}}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, header_sig or "")</code></pre>
      </div>
    </div>

    <div class="card">
      <h2>🛡️ Чекліст Zero-Leak безпеки</h2>
      <ul class="muted">
        <li>Для бекенду використовуйте ключ типу <strong>server</strong>, для браузера — <strong>browser</strong> із заповненим <code>Allowed Origins</code>.</li>
        <li>Усі 4 офіційні плагіни TraceBox очищують паролі, JWT, API-ключі й секрети в URL ще на боці клієнта до відправки, а сервер повторно проганяє вхідні події через Zero-Leak скраббер.</li>
        <li>Опціональні кастомні слова/шаблони для маскування можна задати у вкладці <strong>Налаштування → Безпека і Маскування</strong>.</li>
      </ul>
    </div>
    """
    return _render_public_shell("Інструкції та Плагіни", "guides", body, cfg)
