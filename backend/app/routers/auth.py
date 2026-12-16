from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.deps import extract_jwt_from_request, get_current_user, require_admin
from app.models import ApiKey, AuditLog, Issue, Project, User
from app.schemas import (
    AuditLogItem,
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    ProfileSummaryResponse,
    UserCreateRequest,
    UserResponse,
    UserUpdateRequest,
)
from app.services.audit import record_audit
from app.services.auth_security import (
    check_login_lockout,
    clear_login_failures,
    record_login_failure,
    revoke_token,
)
from app.services.security import (
    SESSION_COOKIE_NAME,
    create_access_token,
    decode_access_token,
    hash_password,
    resolve_client_ip,
    verify_password,
    verify_password_dummy,
)

router = APIRouter(prefix="/api/v1", tags=["auth"])


@router.post("/auth/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    settings = get_settings()
    username = body.username.strip()
    client_ip = resolve_client_ip(request, settings.trusted_proxies)

    await check_login_lockout(db, client_ip, username)

    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if user is None:
        verify_password_dummy(body.password)
        await record_login_failure(db, client_ip, username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    if not user.is_active or not verify_password(body.password, user.password_hash):
        await record_login_failure(db, client_ip, username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    await clear_login_failures(db, client_ip, username)
    user.last_login_at = datetime.now(timezone.utc)
    user.last_login_ip = client_ip[:64]
    await db.commit()
    expires_hours = 24 * 30 if body.remember_me else 24 * 7
    token = create_access_token(
        user_id=user.id,
        username=user.username,
        role=user.role,
        password_hash=user.password_hash,
        secret_key=settings.secret_key,
        expires_hours=expires_hours,
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        max_age=expires_hours * 3600,
        path="/",
    )
    await record_audit(
        db,
        actor=user,
        action="USER_LOGIN",
        entity_type="User",
        entity_id=user.id,
        ip_address=client_ip,
    )
    return LoginResponse(user=UserResponse.model_validate(user), access_token=token)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> Response:
    settings = get_settings()
    token = extract_jwt_from_request(request)
    if token:
        payload = decode_access_token(token, settings.secret_key)
        if payload and payload.get("jti"):
            exp_ts = payload.get("exp")
            exp_dt = (
                datetime.fromtimestamp(int(exp_ts), tz=timezone.utc)
                if exp_ts
                else datetime.now(timezone.utc)
            )
            await revoke_token(db, str(payload["jti"]), exp_dt)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/auth/me", response_model=UserResponse)
async def me(user: User = Depends(get_current_user)) -> UserResponse:
    return UserResponse.model_validate(user)


@router.get("/auth/profile", response_model=ProfileSummaryResponse)
async def profile_summary(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ProfileSummaryResponse:
    settings = get_settings()
    token = extract_jwt_from_request(request)
    payload = decode_access_token(token, settings.secret_key) if token else None
    jti = str(payload.get("jti") or "") if payload else ""
    iat_ts = payload.get("iat") if payload else None
    exp_ts = payload.get("exp") if payload else None

    projects_count = (await db.execute(select(func.count(Project.id)))).scalar_one()
    active_keys_count = (
        await db.execute(select(func.count(ApiKey.id)).where(ApiKey.is_active.is_(True)))
    ).scalar_one()
    unresolved_count = (
        await db.execute(select(func.count(Issue.id)).where(Issue.status == "unresolved"))
    ).scalar_one()

    audit_rows = (
        await db.execute(
            select(AuditLog)
            .where(AuditLog.actor_id == user.id)
            .order_by(desc(AuditLog.created_at), desc(AuditLog.id))
            .limit(10)
        )
    ).scalars().all()

    recent_items: list[AuditLogItem] = []
    for row in audit_rows:
        parsed_details = None
        if row.details_json:
            try:
                parsed_details = json.loads(row.details_json)
            except Exception:
                parsed_details = None
        recent_items.append(
            AuditLogItem(
                id=row.id,
                actor_username=row.actor_username,
                action=row.action,
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                details=parsed_details,
                ip_address=row.ip_address,
                created_at=row.created_at,
            )
        )

    return ProfileSummaryResponse(
        id=user.id,
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
        last_login_ip=user.last_login_ip,
        session_ip=resolve_client_ip(request, settings.trusted_proxies),
        session_user_agent=(request.headers.get("user-agent") or "")[:200] or None,
        session_jti_prefix=jti[:12] if jti else None,
        session_issued_at=datetime.fromtimestamp(int(iat_ts), tz=timezone.utc) if iat_ts else None,
        session_expires_at=datetime.fromtimestamp(int(exp_ts), tz=timezone.utc) if exp_ts else None,
        projects_count=projects_count,
        active_keys_count=active_keys_count,
        unresolved_issues_count=unresolved_count,
        recent_activity=recent_items,
    )


@router.post("/auth/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all_sessions(
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    settings = get_settings()
    now_dt = datetime.now(timezone.utc)
    # Use microsecond-precision cutoff so older tokens (including same-second) are rejected
    # while an immediate fresh login right after logout-all still works cleanly.
    user.tokens_valid_after = now_dt
    token = extract_jwt_from_request(request)
    if token:
        payload = decode_access_token(token, settings.secret_key)
        if payload and payload.get("jti"):
            exp_ts = payload.get("exp")
            exp_dt = datetime.fromtimestamp(int(exp_ts), tz=timezone.utc) if exp_ts else now_dt
            await revoke_token(db, str(payload["jti"]), exp_dt)
    await db.commit()

    await record_audit(
        db,
        actor=user,
        action="USER_LOGOUT_ALL",
        entity_type="User",
        entity_id=user.id,
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.post("/auth/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )
    settings = get_settings()
    user.password_hash = hash_password(body.new_password)
    await db.commit()

    await record_audit(
        db,
        actor=user,
        action="PASSWORD_CHANGED",
        entity_type="User",
        entity_id=user.id,
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )

    token = create_access_token(
        user_id=user.id,
        username=user.username,
        role=user.role,
        password_hash=user.password_hash,
        secret_key=settings.secret_key,
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        max_age=7 * 24 * 3600,
        path="/",
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/users", response_model=list[UserResponse])
async def list_users(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[UserResponse]:
    users = (await db.execute(select(User).order_by(User.id.asc()))).scalars().all()
    return [UserResponse.model_validate(u) for u in users]


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: UserCreateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    username = body.username.strip()
    existing = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already exists",
        )
    new_user = User(
        username=username,
        password_hash=hash_password(body.password),
        role=body.role,
        is_active=True,
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    settings = get_settings()
    await record_audit(
        db,
        actor=admin,
        action="USER_CREATED",
        entity_type="User",
        entity_id=new_user.id,
        details={"username": new_user.username, "role": new_user.role},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    return UserResponse.model_validate(new_user)


@router.patch("/users/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: int,
    body: UserUpdateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    target = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if target.id == admin.id:
        if body.is_active is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot deactivate your own account",
            )
        if body.role is not None and body.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot demote your own admin role",
            )

    changed: dict[str, object] = {}
    if body.role is not None and body.role != target.role:
        target.role = body.role
        changed["role"] = body.role
    if body.is_active is not None and body.is_active != target.is_active:
        target.is_active = body.is_active
        changed["is_active"] = body.is_active
    if body.new_password:
        target.password_hash = hash_password(body.new_password)
        changed["password_reset"] = True

    await db.commit()
    await db.refresh(target)

    if changed:
        settings = get_settings()
        await record_audit(
            db,
            actor=admin,
            action="USER_UPDATED",
            entity_type="User",
            entity_id=target.id,
            details={"username": target.username, **changed},
            ip_address=resolve_client_ip(request, settings.trusted_proxies),
        )
    return UserResponse.model_validate(target)


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> None:
    if user_id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete your own account",
        )
    target = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    username = target.username
    await db.delete(target)
    await db.commit()

    settings = get_settings()
    await record_audit(
        db,
        actor=admin,
        action="USER_DELETED",
        entity_type="User",
        entity_id=user_id,
        details={"username": username},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
