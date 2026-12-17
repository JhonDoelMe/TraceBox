from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.deps import extract_jwt_from_request, get_current_user, require_admin
from app.models import ApiKey, AuditLog, Issue, Project, ProjectMember, User
from app.schemas import (
    AuditLogItem,
    AuthProvidersResponse,
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    ProfileSummaryResponse,
    RegisterRequest,
    SetPasswordRequest,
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
from app.services.settings import (
    get_effective_settings,
    get_google_oauth_credentials,
    load_instance_settings,
)

router = APIRouter(prefix="/api/v1", tags=["auth"])

OAUTH_STATE_COOKIE = "tb_oauth_state"
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,64}$")


async def _serialize_user(db: AsyncSession, user: User) -> UserResponse:
    project_ids = list(
        (
            await db.execute(
                select(ProjectMember.project_id)
                .where(ProjectMember.user_id == user.id)
                .order_by(ProjectMember.project_id.asc())
            )
        ).scalars().all()
    )
    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        avatar_url=user.avatar_url,
        auth_provider=user.auth_provider or "local",
        google_linked=bool(user.google_sub),
        role=user.role,
        all_projects_access=bool(getattr(user, "all_projects_access", False)),
        project_ids=project_ids,
        is_active=user.is_active,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


async def _sync_user_projects(db: AsyncSession, user: User, project_ids: list[int]) -> None:
    clean_ids = sorted({int(pid) for pid in project_ids if int(pid) > 0})
    await db.execute(delete(ProjectMember).where(ProjectMember.user_id == user.id))
    if clean_ids:
        existing_pids = set(
            (await db.execute(select(Project.id).where(Project.id.in_(clean_ids)))).scalars().all()
        )
        for pid in sorted(existing_pids):
            db.add(ProjectMember(project_id=pid, user_id=user.id))


def _sign_oauth_state(secret_key: str, state: str, mode: str, user_id: int | None) -> str:
    ts = str(int(time.time()))
    uid = str(user_id or 0)
    payload = f"{state}:{mode}:{uid}:{ts}"
    sig = hmac.new(secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def _verify_oauth_state(secret_key: str, cookie_val: str | None, state: str) -> tuple[str, int] | None:
    if not cookie_val or not state:
        return None
    parts = cookie_val.split(":")
    if len(parts) != 5:
        return None
    c_state, mode, uid_str, ts_str, sig = parts
    if not hmac.compare_digest(c_state, state):
        return None
    payload = f"{c_state}:{mode}:{uid_str}:{ts_str}"
    expected_sig = hmac.new(secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        ts = int(ts_str)
        uid = int(uid_str)
    except ValueError:
        return None
    if abs(int(time.time()) - ts) > 600:
        return None
    if mode not in ("login", "link"):
        return None
    return (mode, uid)


def _build_google_redirect_uri(request: Request) -> str:
    eff = get_effective_settings()
    public_url = (eff.get("public_url") or "").strip().rstrip("/")
    if public_url:
        return f"{public_url}/api/v1/auth/google/callback"
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/v1/auth/google/callback"


async def _generate_unique_username(db: AsyncSession, email: str, full_name: str | None) -> str:
    local_part = (email.split("@")[0] if "@" in email else (full_name or "user")).lower()
    base = re.sub(r"[^a-z0-9._-]", "_", local_part).strip("._-")
    if len(base) < 3:
        base = f"user_{base}" if base else "user"
    base = base[:54]
    candidate = base
    suffix = 1
    while True:
        exists = (await db.execute(select(User.id).where(User.username == candidate))).scalar_one_or_none()
        if exists is None:
            return candidate
        suffix += 1
        candidate = f"{base}_{suffix}"


def _issue_session_cookie(response: Response, user: User, expires_hours: int = 24 * 7) -> str:
    settings = get_settings()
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
    return token


@router.get("/auth/providers", response_model=AuthProvidersResponse)
async def auth_providers(db: AsyncSession = Depends(get_db)) -> AuthProvidersResponse:
    await load_instance_settings(db)
    eff = get_effective_settings()
    google_ok, _, _ = get_google_oauth_credentials()
    return AuthProvidersResponse(
        allow_self_registration=bool(eff.get("allow_self_registration", True)),
        google_enabled=google_ok,
    )


@router.post("/auth/register", response_model=LoginResponse, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    await load_instance_settings(db)
    eff = get_effective_settings()
    if not eff.get("allow_self_registration", True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Self-registration is disabled by administrator",
        )

    settings = get_settings()
    client_ip = resolve_client_ip(request, settings.trusted_proxies)
    username = body.username.strip()
    email = body.email.strip().lower()
    if not _USERNAME_RE.match(username):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Username must be 3-64 characters (letters, digits, ., _, -)",
        )

    await check_login_lockout(db, client_ip, username)

    existing = (
        await db.execute(
            select(User).where(or_(User.username == username, func.lower(User.email) == email))
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username or email already registered",
        )

    new_user = User(
        username=username,
        email=email,
        full_name=(body.full_name or "").strip() or None,
        auth_provider="local",
        password_hash=hash_password(body.password),
        role="user",  # Always standard user; promotion only by admin
        all_projects_access=False,
        is_active=True,
        last_login_at=datetime.now(timezone.utc),
        last_login_ip=client_ip[:64],
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    token = _issue_session_cookie(response, new_user, expires_hours=24 * 7)
    await record_audit(
        db,
        actor=new_user,
        action="USER_REGISTERED",
        entity_type="User",
        entity_id=new_user.id,
        details={"username": new_user.username, "email": new_user.email, "role": "user"},
        ip_address=client_ip,
    )
    return LoginResponse(user=await _serialize_user(db, new_user), access_token=token)


@router.post("/auth/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    settings = get_settings()
    ident = body.username.strip()
    client_ip = resolve_client_ip(request, settings.trusted_proxies)

    await check_login_lockout(db, client_ip, ident)

    user = (
        await db.execute(
            select(User).where(or_(User.username == ident, func.lower(User.email) == ident.lower()))
        )
    ).scalar_one_or_none()
    if user is None:
        verify_password_dummy(body.password)
        await record_login_failure(db, client_ip, ident)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    if user.auth_provider == "google" or not user.is_active or not verify_password(body.password, user.password_hash):
        await record_login_failure(db, client_ip, ident)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    await clear_login_failures(db, client_ip, ident)
    user.last_login_at = datetime.now(timezone.utc)
    user.last_login_ip = client_ip[:64]
    await db.commit()
    expires_hours = 24 * 30 if body.remember_me else 24 * 7
    token = _issue_session_cookie(response, user, expires_hours=expires_hours)
    await record_audit(
        db,
        actor=user,
        action="USER_LOGIN",
        entity_type="User",
        entity_id=user.id,
        ip_address=client_ip,
    )
    return LoginResponse(user=await _serialize_user(db, user), access_token=token)


@router.get("/auth/google/start")
async def google_oauth_start(
    request: Request,
    mode: str = Query(default="login"),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    await load_instance_settings(db)
    enabled, client_id, _ = get_google_oauth_credentials()
    if not enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google OAuth is not configured or enabled",
        )
    if mode not in ("login", "link"):
        mode = "login"

    settings = get_settings()
    link_user_id: int | None = None
    if mode == "link":
        user = await get_current_user(request, db)
        link_user_id = user.id

    state = secrets.token_urlsafe(32)
    signed_cookie = _sign_oauth_state(settings.secret_key, state, mode, link_user_id)
    redirect_uri = _build_google_redirect_uri(request)
    params = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "access_type": "online",
            "prompt": "select_account",
        }
    )
    resp = RedirectResponse(
        url=f"https://accounts.google.com/o/oauth2/v2/auth?{params}",
        status_code=status.HTTP_302_FOUND,
    )
    resp.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=signed_cookie,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        max_age=600,
        path="/",
    )
    return resp


@router.get("/auth/google/callback")
async def google_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    settings = get_settings()

    def _error_redirect(reason: str) -> RedirectResponse:
        r = RedirectResponse(url=f"/?oauth_error={reason}", status_code=status.HTTP_302_FOUND)
        r.delete_cookie(key=OAUTH_STATE_COOKIE, path="/")
        return r

    if error or not code or not state:
        return _error_redirect("cancelled")

    verified = _verify_oauth_state(settings.secret_key, request.cookies.get(OAUTH_STATE_COOKIE), state)
    if verified is None:
        return _error_redirect("invalid_state")
    mode, link_user_id = verified

    await load_instance_settings(db)
    enabled, client_id, client_secret = get_google_oauth_credentials()
    if not enabled:
        return _error_redirect("disabled")

    redirect_uri = _build_google_redirect_uri(request)
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            token_resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            if token_resp.status_code != 200:
                return _error_redirect("token_exchange_failed")
            access_token = token_resp.json().get("access_token")
            if not access_token:
                return _error_redirect("token_missing")

            userinfo_resp = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if userinfo_resp.status_code != 200:
                return _error_redirect("userinfo_failed")
            info = userinfo_resp.json()
    except Exception:
        return _error_redirect("google_unreachable")

    google_sub = str(info.get("sub") or "").strip()
    email = str(info.get("email") or "").strip().lower()
    email_verified = bool(info.get("email_verified", False))
    full_name = str(info.get("name") or "").strip()[:120] or None
    avatar_url = str(info.get("picture") or "").strip()[:512] or None

    if not google_sub or not email or not email_verified:
        return _error_redirect("unverified_email")

    client_ip = resolve_client_ip(request, settings.trusted_proxies)

    if mode == "link":
        target = (await db.execute(select(User).where(User.id == link_user_id))).scalar_one_or_none()
        if target is None or not target.is_active:
            return _error_redirect("user_not_found")
        dup = (
            await db.execute(
                select(User).where(User.google_sub == google_sub, User.id != target.id)
            )
        ).scalar_one_or_none()
        if dup is not None:
            return _error_redirect("google_already_linked")
        target.google_sub = google_sub
        if not target.email:
            email_taken = (
                await db.execute(
                    select(User).where(func.lower(User.email) == email, User.id != target.id)
                )
            ).scalar_one_or_none()
            if email_taken is None:
                target.email = email
        if full_name and not target.full_name:
            target.full_name = full_name
        if avatar_url:
            target.avatar_url = avatar_url
        target.auth_provider = "both" if target.auth_provider in ("local", "both") else "google"
        await db.commit()
        await record_audit(
            db,
            actor=target,
            action="GOOGLE_LINKED",
            entity_type="User",
            entity_id=target.id,
            details={"email": email},
            ip_address=client_ip,
        )
        r = RedirectResponse(url="/?oauth=linked", status_code=status.HTTP_302_FOUND)
        r.delete_cookie(key=OAUTH_STATE_COOKIE, path="/")
        return r

    # mode == "login"
    user = (await db.execute(select(User).where(User.google_sub == google_sub))).scalar_one_or_none()
    oauth_result = "ok"
    if user is None:
        user = (await db.execute(select(User).where(func.lower(User.email) == email))).scalar_one_or_none()
        if user is not None:
            if not user.is_active:
                return _error_redirect("account_disabled")
            user.google_sub = google_sub
            if user.auth_provider == "local":
                user.auth_provider = "both"
            if full_name and not user.full_name:
                user.full_name = full_name
            if avatar_url:
                user.avatar_url = avatar_url
        else:
            eff = get_effective_settings()
            if not eff.get("allow_self_registration", True):
                return _error_redirect("registration_disabled")
            username = await _generate_unique_username(db, email, full_name)
            user = User(
                username=username,
                email=email,
                full_name=full_name,
                avatar_url=avatar_url,
                google_sub=google_sub,
                auth_provider="google",
                password_hash=hash_password(secrets.token_urlsafe(32)),
                role="user",  # Always standard user; promotion only by admin
                all_projects_access=False,
                is_active=True,
            )
            db.add(user)
            await db.flush()
            oauth_result = "registered"
            await record_audit(
                db,
                actor=user,
                action="USER_REGISTERED_GOOGLE",
                entity_type="User",
                entity_id=user.id,
                details={"username": user.username, "email": email, "role": "user"},
                ip_address=client_ip,
            )
    else:
        if not user.is_active:
            return _error_redirect("account_disabled")
        if full_name and not user.full_name:
            user.full_name = full_name
        if avatar_url:
            user.avatar_url = avatar_url

    user.last_login_at = datetime.now(timezone.utc)
    user.last_login_ip = client_ip[:64]
    await db.commit()
    await db.refresh(user)

    if oauth_result == "ok":
        await record_audit(
            db,
            actor=user,
            action="USER_LOGIN_GOOGLE",
            entity_type="User",
            entity_id=user.id,
            details={"email": email},
            ip_address=client_ip,
        )

    resp = RedirectResponse(url=f"/?oauth={oauth_result}", status_code=status.HTTP_302_FOUND)
    resp.delete_cookie(key=OAUTH_STATE_COOKIE, path="/")
    _issue_session_cookie(resp, user, expires_hours=24 * 30)
    return resp


@router.post("/auth/google/unlink", response_model=UserResponse)
async def google_oauth_unlink(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    if not user.google_sub:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Google account is not linked")
    if user.auth_provider == "google":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set a local password before unlinking Google account",
        )
    user.google_sub = None
    user.auth_provider = "local"
    await db.commit()
    await db.refresh(user)
    settings = get_settings()
    await record_audit(
        db,
        actor=user,
        action="GOOGLE_UNLINKED",
        entity_type="User",
        entity_id=user.id,
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    return await _serialize_user(db, user)


@router.post("/auth/set-password", status_code=status.HTTP_204_NO_CONTENT)
async def set_local_password(
    body: SetPasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    if user.auth_provider != "google":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use change-password for accounts with an existing local password",
        )
    settings = get_settings()
    user.password_hash = hash_password(body.new_password)
    user.auth_provider = "both"
    await db.commit()
    await record_audit(
        db,
        actor=user,
        action="PASSWORD_SET",
        entity_type="User",
        entity_id=user.id,
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    _issue_session_cookie(response, user, expires_hours=24 * 7)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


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
async def me(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    return await _serialize_user(db, user)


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
    return [await _serialize_user(db, u) for u in users]


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: UserCreateRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    username = body.username.strip()
    if not _USERNAME_RE.match(username):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Username must be 3-64 characters (letters, digits, ., _, -)",
        )
    email = body.email.strip().lower() if body.email else None
    existing = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already exists",
        )
    if email:
        existing_email = (
            await db.execute(select(User).where(func.lower(User.email) == email))
        ).scalar_one_or_none()
        if existing_email is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email already exists",
            )
    new_user = User(
        username=username,
        email=email,
        full_name=(body.full_name or "").strip() or None,
        auth_provider="local",
        password_hash=hash_password(body.password),
        role=body.role,
        all_projects_access=True if body.role == "admin" else bool(body.all_projects_access),
        is_active=True,
    )
    db.add(new_user)
    await db.flush()
    if body.role != "admin" and not new_user.all_projects_access:
        await _sync_user_projects(db, new_user, body.project_ids)
    await db.commit()
    await db.refresh(new_user)

    settings = get_settings()
    await record_audit(
        db,
        actor=admin,
        action="USER_CREATED",
        entity_type="User",
        entity_id=new_user.id,
        details={
            "username": new_user.username,
            "role": new_user.role,
            "all_projects_access": new_user.all_projects_access,
        },
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    return await _serialize_user(db, new_user)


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
    if body.email is not None:
        clean_email = body.email.strip().lower() or None
        if clean_email != target.email:
            if clean_email:
                dup = (
                    await db.execute(
                        select(User).where(func.lower(User.email) == clean_email, User.id != target.id)
                    )
                ).scalar_one_or_none()
                if dup is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Email already exists",
                    )
            target.email = clean_email
            changed["email"] = clean_email
    if body.full_name is not None:
        clean_name = body.full_name.strip() or None
        if clean_name != target.full_name:
            target.full_name = clean_name
            changed["full_name"] = clean_name
    if body.role is not None and body.role != target.role:
        target.role = body.role
        changed["role"] = body.role
        if body.role == "admin":
            target.all_projects_access = True
    if body.is_active is not None and body.is_active != target.is_active:
        target.is_active = body.is_active
        changed["is_active"] = body.is_active
    if body.new_password:
        target.password_hash = hash_password(body.new_password)
        if target.auth_provider == "google":
            target.auth_provider = "both"
        changed["password_reset"] = True
    if body.all_projects_access is not None and target.role != "admin":
        if bool(body.all_projects_access) != bool(target.all_projects_access):
            target.all_projects_access = bool(body.all_projects_access)
            changed["all_projects_access"] = target.all_projects_access
    if body.project_ids is not None and target.role != "admin":
        await _sync_user_projects(db, target, body.project_ids)
        changed["project_ids"] = sorted({int(pid) for pid in body.project_ids if int(pid) > 0})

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
    return await _serialize_user(db, target)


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
