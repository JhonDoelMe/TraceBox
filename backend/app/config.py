from __future__ import annotations

import urllib.parse
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.bootstrap import (
    generate_instance_secret,
    load_instance_config,
    save_instance_config,
)

_DEFAULT_SECRET = "dev-only-change-me-in-production-32bytes"
_DEFAULT_ADMIN_PASS = "change-me-immediately"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "TraceBox"
    app_version: str = "0.8.0"
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8095

    secret_key: str = _DEFAULT_SECRET
    database_url: str = "sqlite+aiosqlite:///./data/tracebox.db"
    redis_url: str = ""

    # Optional env bootstrap credentials (if unchanged from default, Web Setup Wizard activates!)
    admin_username: str = "admin"
    admin_password: str = _DEFAULT_ADMIN_PASS

    max_event_body_bytes: int = 262_144  # 256 KB
    default_retention_days: int = 30
    default_rate_limit_rpm: int = 120
    max_events_per_issue: int = 500
    key_reveal_hours: int = 48
    retention_interval_hours: int = 6

    # Instance branding & legal defaults (all editable at runtime via Admin -> Settings)
    instance_name: str = "TraceBox"
    public_url: str = ""
    org_name: str = "TraceBox Self-Hosted"
    contact_email: str = ""
    repo_url: str = ""

    ui_allowed_origins: str = ""
    trusted_proxies: str = "127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8,192.168.0.0/16"

    @field_validator("database_url", mode="before")
    @classmethod
    def _sanitize_database_url(cls, value: str) -> str:
        if not isinstance(value, str):
            return value
        v = value.strip()
        if "://" in v and v.count("@") > 1:
            scheme, rest = v.split("://", 1)
            auth, host_path = rest.rsplit("@", 1)
            if ":" in auth:
                user, password = auth.split(":", 1)
                v = f"{scheme}://{user}:{urllib.parse.quote_plus(password)}@{host_path}"
        return v

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in ("production", "prod")

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.strip().lower().startswith("sqlite")

    @property
    def db_dialect_label(self) -> str:
        low = self.database_url.strip().lower()
        if "postgresql" in low or "postgres" in low:
            return "PostgreSQL"
        if "sqlite" in low:
            return "SQLite (WAL)"
        return "Custom"

    @property
    def has_custom_admin_password(self) -> bool:
        return bool(
            self.admin_password
            and self.admin_password != _DEFAULT_ADMIN_PASS
            and len(self.admin_password) >= 8
        )

    @property
    def ui_origins_list(self) -> list[str]:
        return [o.strip() for o in self.ui_allowed_origins.split(",") if o.strip()]

    def apply_bootstrap_config(
        self,
        *,
        config_path: Path | None = None,
        auto_generate_secret: bool = False,
    ) -> bool:
        """Load Zero-.env bootstrap values from data/instance.config.json."""
        cfg = load_instance_config(config_path)
        applied = False
        dirty = False

        if self.secret_key == _DEFAULT_SECRET:
            cfg_key = str(cfg.get("secret_key") or "").strip()
            if len(cfg_key) >= 32:
                self.secret_key = cfg_key
                applied = True
            elif auto_generate_secret:
                self.secret_key = generate_instance_secret()
                cfg["secret_key"] = self.secret_key
                dirty = True
                applied = True

        if not self.redis_url and cfg.get("redis_url"):
            self.redis_url = str(cfg["redis_url"]).strip()
            applied = True

        if self.database_url == "sqlite+aiosqlite:///./data/tracebox.db" and cfg.get("database_url"):
            self.database_url = str(cfg["database_url"]).strip()
            applied = True

        if dirty:
            save_instance_config(cfg, config_path)
        return applied

    def validate_production_safety(self) -> None:
        if not self.is_production:
            return
        if self.secret_key == _DEFAULT_SECRET or len(self.secret_key) < 32:
            raise RuntimeError(
                "SECRET_KEY must be set to a strong value (>= 32 chars) in production."
            )
        if self.admin_password != _DEFAULT_ADMIN_PASS and len(self.admin_password) < 12:
            raise RuntimeError(
                "ADMIN_PASSWORD must be at least 12 chars when provided via environment in production."
            )

    def sqlite_file_path(self) -> Path | None:
        prefix = "sqlite+aiosqlite:///"
        if not self.database_url.startswith(prefix):
            return None
        raw_path = self.database_url[len(prefix) :]
        if raw_path in (":memory:", "") or raw_path.startswith("file:"):
            return None
        return Path(raw_path)

    def ensure_sqlite_dir(self) -> None:
        db_path = self.sqlite_file_path()
        if db_path is not None:
            db_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
