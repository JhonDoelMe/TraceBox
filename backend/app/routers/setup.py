from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.bootstrap import save_instance_config
from app.database import get_db
from app.models import User
from app.schemas import (
    LoginResponse,
    SetupCompleteRequest,
    SetupStatusResponse,
    UserResponse,
)
from app.services.audit import record_audit
from app.services.security import (
    SESSION_COOKIE_NAME,
    create_access_token,
    hash_password,
    resolve_client_ip,
)
from app.services.settings import save_instance_settings

router = APIRouter(prefix="/api/v1/setup", tags=["setup"])


@router.get("/status", response_model=SetupStatusResponse)
async def setup_status(db: AsyncSession = Depends(get_db)) -> SetupStatusResponse:
    settings = get_settings()
    user_count = (await db.execute(select(func.count(User.id)))).scalar_one()
    return SetupStatusResponse(
        setup_required=(user_count == 0),
        version=settings.app_version,
        db_dialect=settings.db_dialect_label,
    )


@router.post("/complete", response_model=LoginResponse, status_code=status.HTTP_201_CREATED)
async def complete_setup(
    body: SetupCompleteRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    """First-run Web Setup Wizard (works ONLY when zero users exist in the DB)."""
    user_count = (await db.execute(select(func.count(User.id)))).scalar_one()
    if user_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Instance is already initialized",
        )

    settings = get_settings()
    admin = User(
        username=body.admin_username.strip(),
        password_hash=hash_password(body.admin_password),
        role="admin",
        is_active=True,
    )
    db.add(admin)
    await db.commit()
    await db.refresh(admin)

    await save_instance_settings(
        db,
        {
            "instance_name": body.instance_name.strip(),
            "org_name": body.org_name.strip(),
            "public_url": (body.public_url or "").strip(),
            "contact_email": (body.contact_email or "").strip(),
        },
    )

    try:
        save_instance_config({"setup_completed": True})
    except OSError:
        pass

    token = create_access_token(
        user_id=admin.id,
        username=admin.username,
        role=admin.role,
        password_hash=admin.password_hash,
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
    await record_audit(
        db,
        actor=admin,
        action="SETUP_COMPLETED",
        entity_type="System",
        entity_id="setup",
        details={"instance_name": body.instance_name.strip(), "org_name": body.org_name.strip()},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    return LoginResponse(user=UserResponse.model_validate(admin), access_token=token)
