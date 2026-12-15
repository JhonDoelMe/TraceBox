"""Build a standalone Zero-.env TraceBox installation archive (install.zip + .sha256).

Usage:
    python scripts/build_install_zip.py
"""
from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "dist"

INCLUDE_ROOT_FILES = (
    "LICENSE",
    "README.md",
    ".env.example",
    "Dockerfile",
    ".dockerignore",
    "docker-compose.yml",
)

INCLUDE_DIRS = (
    "backend",
    "frontend",
    "sdk",
    "deploy",
)

EXCLUDE_DIR_NAMES = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        "tests",
        "data",
        "dist",
    }
)

EXCLUDE_SUFFIXES = frozenset({".pyc", ".pyo", ".db", ".db-wal", ".db-shm", ".log"})

START_SH = """#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p data
if [ ! -d backend/.venv ]; then
  python3 -m venv backend/.venv
  backend/.venv/bin/pip install --upgrade pip
  backend/.venv/bin/pip install -r backend/requirements.txt
fi
cd backend
export APP_ENV="${APP_ENV:-production}"
export DATABASE_URL="${DATABASE_URL:-sqlite+aiosqlite:///../data/tracebox.db}"
export TRACEBOX_INSTANCE_CONFIG="${TRACEBOX_INSTANCE_CONFIG:-../data/instance.config.json}"
./.venv/bin/alembic upgrade head
exec ./.venv/bin/uvicorn app.main:app --host "${APP_HOST:-127.0.0.1}" --port "${APP_PORT:-8095}" --proxy-headers
"""

START_PS1 = """$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force -Path "data" | Out-Null
if (-not (Test-Path "backend\\.venv\\Scripts\\python.exe")) {
    python -m venv backend\\.venv
    & backend\\.venv\\Scripts\\pip.exe install --upgrade pip
    & backend\\.venv\\Scripts\\pip.exe install -r backend\\requirements.txt
}
Set-Location (Join-Path $PSScriptRoot "backend")
if (-not $env:APP_ENV) { $env:APP_ENV = "production" }
if (-not $env:DATABASE_URL) { $env:DATABASE_URL = "sqlite+aiosqlite:///../data/tracebox.db" }
if (-not $env:TRACEBOX_INSTANCE_CONFIG) { $env:TRACEBOX_INSTANCE_CONFIG = "../data/instance.config.json" }
& .\\.venv\\Scripts\\alembic.exe upgrade head
$hostBind = if ($env:APP_HOST) { $env:APP_HOST } else { "127.0.0.1" }
$portBind = if ($env:APP_PORT) { $env:APP_PORT } else { "8095" }
& .\\.venv\\Scripts\\uvicorn.exe app.main:app --host $hostBind --port $portBind --proxy-headers
"""


def _read_version() -> str:
    cfg = (ROOT / "backend" / "app" / "config.py").read_text(encoding="utf-8")
    m = re.search(r'app_version:\s*str\s*=\s*"([^"]+)"', cfg)
    return m.group(1) if m else "0.0.0"


def build_install_zip(output_dir: Path | None = None) -> tuple[Path, str, int]:
    version = _read_version()
    out_dir = output_dir or DIST_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"tracebox-v{version}-install.zip"

    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in INCLUDE_ROOT_FILES:
            p = ROOT / rel
            if p.is_file():
                zf.write(p, arcname=rel)
                file_count += 1

        for top_dir in INCLUDE_DIRS:
            base = ROOT / top_dir
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if not p.is_file():
                    continue
                if any(part in EXCLUDE_DIR_NAMES for part in p.relative_to(ROOT).parts):
                    continue
                if p.suffix.lower() in EXCLUDE_SUFFIXES or p.name.startswith(".env"):
                    continue
                zf.write(p, arcname=p.relative_to(ROOT).as_posix())
                file_count += 1

        # Add standalone launchers (executable mode for start.sh)
        sh_info = zipfile.ZipInfo("start.sh")
        sh_info.external_attr = 0o755 << 16
        zf.writestr(sh_info, START_SH.encode("utf-8"))
        zf.writestr("start.ps1", START_PS1.encode("utf-8"))
        file_count += 2

    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path = Path(str(zip_path) + ".sha256")
    sha_path.write_text(f"{sha}  {zip_path.name}\n", encoding="utf-8")
    return zip_path, sha, file_count


def main() -> None:
    zip_path, sha, count = build_install_zip()
    print(f"Built {zip_path.name} ({count} files, {zip_path.stat().st_size} bytes)")
    print(f"SHA-256: {sha}")


if __name__ == "__main__":
    main()
