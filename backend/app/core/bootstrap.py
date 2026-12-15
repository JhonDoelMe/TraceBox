from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path("./data/instance.config.json")


def get_instance_config_path() -> Path:
    custom = os.environ.get("TRACEBOX_INSTANCE_CONFIG", "").strip()
    if custom:
        return Path(custom)
    return DEFAULT_CONFIG_PATH


def instance_config_exists(path: Path | None = None) -> bool:
    return (path or get_instance_config_path()).is_file()


def load_instance_config(path: Path | None = None) -> dict[str, Any]:
    target = path or get_instance_config_path()
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_instance_config(data: dict[str, Any], path: Path | None = None) -> Path:
    target = path or get_instance_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = load_instance_config(target)
    merged = {**existing, **data}
    target.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def generate_instance_secret() -> str:
    return secrets.token_hex(32)


def has_env_file() -> bool:
    return Path(".env").is_file() or Path("../.env").is_file()
