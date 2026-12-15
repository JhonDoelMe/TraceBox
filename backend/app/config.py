from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_SECRET = "dev-only-change-me-in-production-32bytes"
_DEFAULT_ADMIN_PASS = "change-me-immediately"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "TraceBox"
    app_version: str = "0.3.0"
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8090

    secret_key: str = _DEFAULT_SECRET
    database_url: str = "sqlite+aiosqlite:///./data/tracebox.db"

    admin_username: str = "admin"
    admin_password: str = _DEFAULT_ADMIN_PASS

    max_event_body_bytes: int = 262_144  # 256 KB
    default_retention_days: int = 30
    default_rate_limit_rpm: int = 120
    key_reveal_hours: int = 48
    retention_interval_hours: int = 6

    # Instance branding & legal defaults (all editable at runtime via Admin -> Settings)
    instance_name: str = "TraceBox"
    public_url: str = ""
    org_name: str = "TraceBox Self-Hosted"
    contact_email: str = ""
    repo_url: str = ""

    ui_allowed_origins: str = ""

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @property
    def ui_origins_list(self) -> list[str]:
        return [o.strip() for o in self.ui_allowed_origins.split(",") if o.strip()]

    def validate_production_safety(self) -> None:
        if not self.is_production:
            return
        if self.secret_key == _DEFAULT_SECRET or len(self.secret_key) < 32:
            raise RuntimeError(
                "SECRET_KEY must be set to a strong value (>= 32 chars) in production."
            )
        if self.admin_password == _DEFAULT_ADMIN_PASS or len(self.admin_password) < 12:
            raise RuntimeError(
                "ADMIN_PASSWORD must be changed to a strong password (>= 12 chars) in production."
            )

    def ensure_sqlite_dir(self) -> None:
        prefix = "sqlite+aiosqlite:///"
        if not self.database_url.startswith(prefix):
            return
        raw_path = self.database_url[len(prefix) :]
        if raw_path in (":memory:", "") or raw_path.startswith("file:"):
            return
        db_path = Path(raw_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
