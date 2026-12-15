from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database import Base, dispose_engine, get_engine, get_session_factory, init_db_engine
from app.main import create_app
from app.models import ApiKey, Project
from app.services.rate_limiter import rate_limiter
from app.services.security import generate_api_key
from app.services.settings import reset_settings_cache


@pytest_asyncio.fixture
async def test_settings(tmp_path: Path) -> AsyncIterator[Settings]:
    db_file = tmp_path / "test_tracebox.db"
    settings = Settings(
        app_env="development",
        secret_key="test-secret-key-at-least-32-chars-long-0123456789",
        admin_username="admin",
        admin_password="TestAdminPassword123!",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        max_event_body_bytes=65_536,
        retention_interval_hours=24,
    )
    get_settings.cache_clear()
    rate_limiter.reset()
    reset_settings_cache()
    init_db_engine(settings)
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield settings
    finally:
        await dispose_engine()
        get_settings.cache_clear()
        rate_limiter.reset()
        reset_settings_cache()


@pytest_asyncio.fixture
async def db_session(test_settings: Settings) -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


@pytest_asyncio.fixture
async def client(test_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr("app.routers.ingest.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.health.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.auth.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.projects.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.webhooks.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.sentry.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.services.webhooks.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.services.notifications.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.settings.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.setup.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.routers.system.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.services.settings.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.deps.get_settings", lambda: test_settings)
    app = create_app(test_settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest_asyncio.fixture
async def project_with_key(db_session: AsyncSession) -> tuple[Project, ApiKey, str]:
    project = Project(slug="demo-service", name="Demo Service", platform="python", retention_days=30)
    db_session.add(project)
    await db_session.flush()

    raw_key, prefix, key_hash = generate_api_key()
    api_key = ApiKey(
        project_id=project.id,
        label="backend",
        key_prefix=prefix,
        key_hash=key_hash,
        key_type="server",
        rate_limit_rpm=10,
        is_active=True,
    )
    db_session.add(api_key)
    await db_session.commit()
    return project, api_key, raw_key
