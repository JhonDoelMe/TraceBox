from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.models import ProjectMember, User
from app.services.auth_security import is_token_revoked
from app.services.security import (
    SESSION_COOKIE_NAME,
    decode_access_token,
    password_signature,
)


def extract_jwt_from_request(request: Request) -> str | None:
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if token and not token.startswith("tbx_"):
            return token
    return None


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    token = extract_jwt_from_request(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    settings = get_settings()
    payload = decode_access_token(token, settings.secret_key)
    if not payload or "sub" not in payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
        )
    if await is_token_revoked(db, payload.get("jti")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session revoked",
        )
    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session subject",
        ) from exc

    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )
    if payload.get("pwd_sig") != password_signature(user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session invalidated",
        )
    if user.tokens_valid_after is not None:
        tva = user.tokens_valid_after
        if tva.tzinfo is None:
            tva = tva.replace(tzinfo=timezone.utc)
        iat_us = payload.get("iat_us")
        if iat_us is not None:
            if int(iat_us) < int(tva.timestamp() * 1_000_000):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session invalidated",
                )
        else:
            iat = payload.get("iat")
            if iat is None or int(iat) < int(tva.timestamp()):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session invalidated",
                )
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return user


async def require_member_or_admin(user: User = Depends(get_current_user)) -> User:
    if user.role not in ("admin", "member"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Member or admin privileges required",
        )
    return user


async def get_accessible_project_ids(db: AsyncSession, user: User) -> set[int] | None:
    """Return None if user has unrestricted access to all projects, else set of allowed project IDs."""
    if user.role == "admin" or getattr(user, "all_projects_access", False):
        return None
    rows = (
        await db.execute(select(ProjectMember.project_id).where(ProjectMember.user_id == user.id))
    ).scalars().all()
    return set(rows)


async def ensure_project_access(db: AsyncSession, user: User, project_id: int) -> None:
    allowed = await get_accessible_project_ids(db, user)
    if allowed is not None and project_id not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to this project is restricted",
        )
