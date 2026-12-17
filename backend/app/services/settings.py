from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models import InstanceSetting, utcnow
from app.services.security import decrypt_secret, encrypt_secret

ALLOWED_SETTING_KEYS: frozenset[str] = frozenset(
    {
        "instance_name",
        "public_url",
        "org_name",
        "contact_email",
        "repo_url",
        "default_retention_days",
        "key_reveal_hours",
        "max_event_body_bytes",
        "default_rate_limit_rpm",
        "max_events_per_issue",
        "retention_interval_hours",
        "custom_scrub_patterns",
        "notify_enabled",
        "notify_new_issue",
        "notify_regression",
        "notify_min_level",
        "notify_cooldown_seconds",
        "allow_self_registration",
        "google_oauth_enabled",
        "google_client_id",
        "google_client_secret",
    }
)

_runtime_cache: dict[str, str] = {}


def reset_settings_cache() -> None:
    _runtime_cache.clear()


async def load_instance_settings(db: AsyncSession) -> dict[str, str]:
    rows = (await db.execute(select(InstanceSetting))).scalars().all()
    _runtime_cache.clear()
    for row in rows:
        if row.key in ALLOWED_SETTING_KEYS:
            _runtime_cache[row.key] = row.value
    return dict(_runtime_cache)


async def save_instance_settings(db: AsyncSession, updates: dict[str, Any]) -> dict[str, Any]:
    now = utcnow()
    for key, raw_val in updates.items():
        if key not in ALLOWED_SETTING_KEYS or raw_val is None:
            continue
        str_val = str(raw_val).strip()
        if key in ("public_url", "repo_url"):
            str_val = str_val.rstrip("/")
        if key == "google_client_secret":
            if str_val and not str_val.startswith("enc:"):
                str_val = "enc:" + encrypt_secret(str_val, get_settings().secret_key)
        existing = (
            await db.execute(select(InstanceSetting).where(InstanceSetting.key == key))
        ).scalar_one_or_none()
        if existing is None:
            db.add(InstanceSetting(key=key, value=str_val, updated_at=now))
        else:
            existing.value = str_val
            existing.updated_at = now
        _runtime_cache[key] = str_val

    await db.commit()
    return get_effective_settings()


def _effective_str(key: str, fallback: str) -> str:
    if key in _runtime_cache:
        return _runtime_cache[key]
    return fallback


def _effective_int(key: str, fallback: int, *, min_val: int, max_val: int) -> int:
    raw = _runtime_cache.get(key)
    if raw is not None and raw != "":
        try:
            parsed = int(raw)
            return max(min_val, min(max_val, parsed))
        except ValueError:
            pass
    return max(min_val, min(max_val, fallback))


def _effective_bool(key: str, fallback: bool) -> bool:
    raw = _runtime_cache.get(key)
    if raw is None or raw == "":
        return fallback
    return raw.strip().lower() in ("1", "true", "yes", "on")


def get_effective_settings(settings: Settings | None = None) -> dict[str, Any]:
    cfg = settings or get_settings()
    return {
        "instance_name": _effective_str("instance_name", cfg.instance_name) or "TraceBox",
        "version": cfg.app_version,
        "public_url": _effective_str("public_url", cfg.public_url).rstrip("/"),
        "org_name": _effective_str("org_name", cfg.org_name) or "TraceBox Self-Hosted",
        "contact_email": _effective_str("contact_email", cfg.contact_email),
        "repo_url": _effective_str("repo_url", cfg.repo_url).rstrip("/"),
        "default_retention_days": _effective_int(
            "default_retention_days", cfg.default_retention_days, min_val=1, max_val=365
        ),
        "key_reveal_hours": _effective_int(
            "key_reveal_hours", cfg.key_reveal_hours, min_val=1, max_val=168
        ),
        "max_event_body_bytes": _effective_int(
            "max_event_body_bytes", cfg.max_event_body_bytes, min_val=4096, max_val=2_097_152
        ),
        "default_rate_limit_rpm": _effective_int(
            "default_rate_limit_rpm", cfg.default_rate_limit_rpm, min_val=1, max_val=10000
        ),
        "max_events_per_issue": _effective_int(
            "max_events_per_issue", cfg.max_events_per_issue, min_val=10, max_val=10000
        ),
        "retention_interval_hours": _effective_int(
            "retention_interval_hours", cfg.retention_interval_hours, min_val=1, max_val=168
        ),
        "custom_scrub_patterns": _effective_str("custom_scrub_patterns", ""),
        "notify_enabled": _effective_bool("notify_enabled", True),
        "notify_new_issue": _effective_bool("notify_new_issue", True),
        "notify_regression": _effective_bool("notify_regression", True),
        "notify_min_level": (
            _effective_str("notify_min_level", "error").lower()
            if _effective_str("notify_min_level", "error").lower() in ("info", "warning", "error", "fatal")
            else "error"
        ),
        "notify_cooldown_seconds": _effective_int(
            "notify_cooldown_seconds", 60, min_val=0, max_val=3600
        ),
        "allow_self_registration": _effective_bool("allow_self_registration", True),
        "google_oauth_enabled": _effective_bool("google_oauth_enabled", False),
        "google_client_id": _effective_str("google_client_id", ""),
        "google_client_secret_set": bool(_effective_str("google_client_secret", "")),
    }


def get_google_oauth_credentials(settings: Settings | None = None) -> tuple[bool, str, str]:
    cfg = settings or get_settings()
    enabled = _effective_bool("google_oauth_enabled", False)
    client_id = _effective_str("google_client_id", "").strip()
    raw_secret = _effective_str("google_client_secret", "").strip()
    client_secret = ""
    if raw_secret:
        if raw_secret.startswith("enc:"):
            client_secret = decrypt_secret(raw_secret[4:], cfg.secret_key) or ""
        else:
            client_secret = raw_secret
    return (bool(enabled and client_id and client_secret), client_id, client_secret)
