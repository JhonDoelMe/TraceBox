from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings, get_settings
from app.database import dispose_engine, get_session_factory, init_db_engine
from app.routers import (
    auth,
    health,
    ingest,
    issues,
    legal,
    notifications as notifications_router,
    projects,
    public_hub,
    reports as reports_router,
    sentry as sentry_router,
    settings as settings_router,
    setup,
    system,
    webhooks as webhooks_router,
)
from app.services.bootstrap import ensure_initial_admin
from app.services.notifications import drain_notification_tasks
from app.services.redis_store import close_redis, init_redis
from app.services.retention import purge_expired_events
from app.services.security import SESSION_COOKIE_NAME, is_trusted_proxy
from app.services.settings import get_effective_settings, load_instance_settings
from app.services.webhooks import drain_webhook_tasks

logger = logging.getLogger("tracebox")

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


async def _retention_loop() -> None:
    while True:
        hours = int(get_effective_settings().get("retention_interval_hours", 6))
        interval_seconds = max(300, hours * 3600)
        await asyncio.sleep(interval_seconds)
        try:
            factory = get_session_factory()
            async with factory() as session:
                await purge_expired_events(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Retention background loop failed")


def _origin_matches_host(origin: str, request: Request, trusted_proxies: str) -> bool:
    parsed = urlparse(origin.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    peer_ip = request.client.host if request.client else ""
    if is_trusted_proxy(peer_ip, trusted_proxies):
        req_host = (
            request.headers.get("x-forwarded-host")
            or request.headers.get("host")
            or ""
        ).split(",")[0].strip().lower()
    else:
        req_host = (request.headers.get("host") or "").split(",")[0].strip().lower()
    return bool(req_host) and parsed.netloc.lower() == req_host


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # Zero-.env bootstrap: auto-generate SECRET_KEY into data/instance.config.json if unset
        cfg.apply_bootstrap_config(auto_generate_secret=True)
        cfg.validate_production_safety()
        init_db_engine(cfg)
        await init_redis(cfg.redis_url)

        factory = get_session_factory()
        async with factory() as session:
            await ensure_initial_admin(session, cfg)
            await load_instance_settings(session)

        retention_task = asyncio.create_task(_retention_loop())
        try:
            yield
        finally:
            retention_task.cancel()
            try:
                await retention_task
            except asyncio.CancelledError:
                pass
            await drain_webhook_tasks(timeout=5.0)
            await drain_notification_tasks(timeout=5.0)
            await close_redis()
            await dispose_engine()

    docs_url = None if cfg.is_production else "/docs"
    redoc_url = None if cfg.is_production else "/redoc"
    openapi_url = None if cfg.is_production else "/openapi.json"

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def security_headers_and_csrf(request: Request, call_next):
        # CSRF Origin/Referer verification for cookie-authenticated mutations (excluding API-key ingest)
        if (
            request.method in _MUTATING_METHODS
            and request.url.path.startswith("/api/v1/")
            and request.url.path != "/api/v1/ingest"
            and SESSION_COOKIE_NAME in request.cookies
        ):
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            source = origin or referer
            if source and not _origin_matches_host(source, request, cfg.trusted_proxies):
                parsed_src = urlparse(source.strip())
                src_origin = f"{parsed_src.scheme}://{parsed_src.netloc}".rstrip("/").lower()
                allowed_ui = [o.rstrip("/").lower() for o in cfg.ui_origins_list]
                if src_origin not in allowed_ui:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "CSRF origin mismatch"},
                    )

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: https://*.googleusercontent.com; "
                "connect-src 'self'; "
                "object-src 'none'; "
                "frame-ancestors 'none'; "
                "base-uri 'self'; "
                "form-action 'self'"
            ),
        )
        return response

    app.include_router(health.router)
    app.include_router(ingest.router)
    app.include_router(sentry_router.router)
    app.include_router(setup.router)
    app.include_router(auth.router)
    app.include_router(projects.router)
    app.include_router(webhooks_router.router)
    app.include_router(issues.router)
    app.include_router(notifications_router.router)
    app.include_router(reports_router.router)
    app.include_router(settings_router.router)
    app.include_router(system.router)
    app.include_router(legal.router)
    app.include_router(public_hub.router)

    if FRONTEND_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "index.html")

        @app.get("/favicon.svg", include_in_schema=False)
        async def serve_favicon() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "icons" / "favicon.svg", media_type="image/svg+xml")

        @app.get("/apple-touch-icon.png", include_in_schema=False)
        async def serve_apple_icon() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "icons" / "apple-touch-icon.png", media_type="image/png")

        @app.get("/manifest.json", include_in_schema=False)
        async def serve_manifest() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "manifest.json", media_type="application/manifest+json")

        @app.get("/sw.js", include_in_schema=False)
        async def serve_sw() -> FileResponse:
            return FileResponse(
                FRONTEND_DIR / "sw.js",
                media_type="application/javascript",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
            )

    return app


app = create_app()
