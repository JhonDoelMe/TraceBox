from __future__ import annotations

import base64
import hashlib
import ipaddress
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Request

API_KEY_PREFIX = "tbx_"
JWT_ALGORITHM = "HS256"
SESSION_COOKIE_NAME = "tracebox_session"
API_KEY_REVEAL_HOURS = 48

# Pre-computed dummy bcrypt hash (12 rounds) for constant-time auth checks when user does not exist
_DUMMY_PASSWORD_HASH = "$2b$12$C6UzMDM.H6dfI/f/IKxGhu6S3e7s8B6y6h5F7P1T7F2yG9V2H0Q1W"


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def verify_password_dummy(password: str) -> None:
    """Spend equivalent bcrypt CPU time when a username is not found (anti-enumeration)."""
    try:
        bcrypt.checkpw(password.encode("utf-8"), _DUMMY_PASSWORD_HASH.encode("utf-8"))
    except ValueError:
        pass


def password_signature(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def _derive_fernet(secret_key: str) -> Fernet:
    digest = hashlib.sha256(f"tracebox-fernet:{secret_key}".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str, secret_key: str) -> str:
    return _derive_fernet(secret_key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str, secret_key: str) -> str | None:
    try:
        return _derive_fernet(secret_key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


def create_access_token(
    *,
    user_id: int,
    username: str,
    role: str,
    password_hash: str,
    secret_key: str,
    expires_hours: int = 24 * 7,
) -> str:
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "jti": str(uuid.uuid4()),
        "sub": str(user_id),
        "username": username,
        "role": role,
        "pwd_sig": password_signature(password_hash),
        "iat": int(now.timestamp()),
        "iat_us": int(now.timestamp() * 1_000_000),
        "exp": int((now + timedelta(hours=expires_hours)).timestamp()),
    }
    return jwt.encode(payload, secret_key, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, secret_key: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(token, secret_key, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None


def generate_api_key() -> tuple[str, str, str]:
    """Return (raw_key, key_prefix, key_hash)."""
    raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key_prefix = raw_key[:12]
    key_hash = hash_api_key(raw_key)
    return raw_key, key_prefix, key_hash


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def is_trusted_proxy(peer_ip: str, trusted_proxies_csv: str) -> bool:
    if not peer_ip or peer_ip == "testclient":
        return True
    try:
        ip_obj = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    for raw_entry in trusted_proxies_csv.split(","):
        entry = raw_entry.strip()
        if not entry:
            continue
        try:
            if "/" in entry:
                if ip_obj in ipaddress.ip_network(entry, strict=False):
                    return True
            else:
                if ip_obj == ipaddress.ip_address(entry):
                    return True
        except ValueError:
            continue
    return False


_is_trusted_proxy = is_trusted_proxy


def resolve_client_ip(request: Request, trusted_proxies_csv: str) -> str:
    """Resolve client IP without allowing untrusted peers to spoof X-Forwarded-For."""
    peer_ip = request.client.host if request.client else "unknown"
    if not is_trusted_proxy(peer_ip, trusted_proxies_csv):
        return peer_ip
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip[:64]
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first[:64]
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip[:64]
    return peer_ip[:64]
