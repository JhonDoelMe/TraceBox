from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings, get_settings
from app.database import dispose_engine, get_session_factory, init_db_engine
from app.routers import auth, health, ingest, issues, legal, projects, settings as settings_router
from app.services.bootstrap import ensure_initial_admin
from app.services.retention import purge_expired_events
from app.services.settings import load_instance_settings

logger = logging.getLogger("tracebox")

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


async def _retention_loop(interval_hours: int) -> None:
    interval_seconds = max(300, interval_hours * 3600)
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            factory = get_session_factory()
            async with factory() as session:
                await purge_expired_events(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Retention background loop failed")


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        cfg.validate_production_safety()
        init_db_engine(cfg)

        factory = get_session_factory()
        async with factory() as session:
            await ensure_initial_admin(session, cfg)
            await load_instance_settings(session)

        retention_task = asyncio.create_task(_retention_loop(cfg.retention_interval_hours))
        try:
            yield
        finally:
            retention_task.cancel()
            try:
                await retention_task
            except asyncio.CancelledError:
                pass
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

    app.include_router(health.router)
    app.include_router(ingest.router)
    app.include_router(auth.router)
    app.include_router(projects.router)
    app.include_router(issues.router)
    app.include_router(settings_router.router)
    app.include_router(legal.router)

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
