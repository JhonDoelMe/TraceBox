from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.deps import ensure_project_manage, get_accessible_project_ids, get_current_user
from app.models import ApiKey, Issue, Project, User
from app.schemas import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyResponse,
    ApiKeyRevealResponse,
    ApiKeyUpdateRequest,
    Breadcrumb,
    IngestEventRequest,
    IngestEventResponse,
    ProjectCreateRequest,
    ProjectResponse,
    ProjectUpdateRequest,
    StackFrame,
)
from app.services.audit import record_audit
from app.services.ingest import ingest_event
from app.services.security import (
    decrypt_secret,
    encrypt_secret,
    generate_api_key,
    resolve_client_ip,
)
from app.services.settings import get_effective_settings

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
}


def _set_no_store(response: Response) -> None:
    for k, v in _NO_STORE_HEADERS.items():
        response.headers[k] = v


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _serialize_key(api_key: ApiKey, now: datetime | None = None) -> ApiKeyResponse:
    now_utc = now or datetime.now(timezone.utc)
    reveal_until = _to_utc(api_key.reveal_until)
    remaining = 0
    can_reveal = False
    if api_key.is_active and api_key.encrypted_key and reveal_until and reveal_until > now_utc:
        remaining = int((reveal_until - now_utc).total_seconds())
        can_reveal = remaining > 0

    return ApiKeyResponse(
        id=api_key.id,
        project_id=api_key.project_id,
        label=api_key.label,
        key_prefix=api_key.key_prefix,
        key_type=api_key.key_type,
        allowed_origins=api_key.allowed_origins,
        rate_limit_rpm=api_key.rate_limit_rpm,
        is_active=api_key.is_active,
        last_used_at=api_key.last_used_at,
        created_at=api_key.created_at,
        can_reveal=can_reveal,
        reveal_until=reveal_until if can_reveal else None,
        reveal_remaining_seconds=remaining,
    )


@router.get("", response_model=list[ProjectResponse])
async def list_projects(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ProjectResponse]:
    allowed = await get_accessible_project_ids(db, user)
    stmt = select(Project).order_by(Project.id.asc())
    if allowed is not None:
        if not allowed:
            return []
        stmt = stmt.where(Project.id.in_(allowed))
    projects = (await db.execute(stmt)).scalars().all()
    counts_rows = (
        await db.execute(
            select(Issue.project_id, func.count(Issue.id))
            .where(Issue.status == "unresolved")
            .group_by(Issue.project_id)
        )
    ).all()
    unresolved_map = {pid: cnt for pid, cnt in counts_rows}

    result: list[ProjectResponse] = []
    for proj in projects:
        item = ProjectResponse.model_validate(proj)
        item.unresolved_count = unresolved_map.get(proj.id, 0)
        item.can_manage = (user.role == "admin") or (proj.owner_id == user.id)
        result.append(item)
    return result


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ProjectResponse:
    existing = (await db.execute(select(Project).where(Project.slug == body.slug))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Project with this slug already exists",
        )
    project = Project(
        name=body.name.strip(),
        slug=body.slug,
        platform=body.platform.strip().lower() or "other",
        retention_days=body.retention_days,
        owner_id=user.id,
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)
    item = ProjectResponse.model_validate(project)
    item.can_manage = True
    return item


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: int,
    body: ProjectUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ProjectResponse:
    await ensure_project_manage(db, user, project_id)
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if body.name is not None:
        project.name = body.name.strip()
    if body.platform is not None:
        project.platform = body.platform.strip().lower() or "other"
    if body.retention_days is not None:
        project.retention_days = body.retention_days
    await db.commit()
    await db.refresh(project)
    item = ProjectResponse.model_validate(project)
    item.can_manage = True
    return item


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await ensure_project_manage(db, user, project_id)
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    await db.delete(project)
    await db.commit()


@router.get("/{project_id}/keys", response_model=list[ApiKeyResponse])
async def list_project_keys(
    project_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ApiKeyResponse]:
    await ensure_project_manage(db, user, project_id)
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    keys = (
        await db.execute(
            select(ApiKey).where(ApiKey.project_id == project_id).order_by(ApiKey.id.desc())
        )
    ).scalars().all()
    now = datetime.now(timezone.utc)
    # Lazily scrub expired reveal secrets
    dirty = False
    for k in keys:
        ru = _to_utc(k.reveal_until)
        if k.encrypted_key and (not ru or ru <= now or not k.is_active):
            k.encrypted_key = None
            k.reveal_until = None
            dirty = True
    if dirty:
        await db.commit()
    return [_serialize_key(k, now) for k in keys]


@router.post(
    "/{project_id}/keys",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project_key(
    project_id: int,
    body: ApiKeyCreateRequest,
    request: Request,
    response: Response,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreatedResponse:
    await ensure_project_manage(db, admin, project_id)
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    settings = get_settings()
    eff = get_effective_settings(settings)
    raw_key, key_prefix, key_hash = generate_api_key()
    now = datetime.now(timezone.utc)
    reveal_until = now + timedelta(hours=eff["key_reveal_hours"])

    api_key = ApiKey(
        project_id=project.id,
        label=body.label.strip(),
        key_prefix=key_prefix,
        key_hash=key_hash,
        encrypted_key=encrypt_secret(raw_key, settings.secret_key),
        reveal_until=reveal_until,
        key_type=body.key_type,
        allowed_origins=body.allowed_origins.strip() if body.allowed_origins else None,
        rate_limit_rpm=body.rate_limit_rpm,
        is_active=True,
    )
    db.add(api_key)
    await db.commit()
    await db.refresh(api_key)

    await record_audit(
        db,
        actor=admin,
        action="API_KEY_CREATED",
        entity_type="ApiKey",
        entity_id=api_key.id,
        details={"project_id": project.id, "label": api_key.label, "key_type": api_key.key_type},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    _set_no_store(response)
    base = _serialize_key(api_key, now)
    return ApiKeyCreatedResponse(**base.model_dump(), raw_key=raw_key)


@router.get("/{project_id}/keys/{key_id}/reveal", response_model=ApiKeyRevealResponse)
async def reveal_project_key(
    project_id: int,
    key_id: int,
    request: Request,
    response: Response,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyRevealResponse:
    await ensure_project_manage(db, admin, project_id)
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")

    now = datetime.now(timezone.utc)
    reveal_until = _to_utc(api_key.reveal_until)
    if not api_key.is_active or not api_key.encrypted_key or not reveal_until or reveal_until <= now:
        if api_key.encrypted_key is not None:
            api_key.encrypted_key = None
            api_key.reveal_until = None
            await db.commit()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="48-hour key reveal window has expired or key was locked",
        )

    settings = get_settings()
    raw_key = decrypt_secret(api_key.encrypted_key, settings.secret_key)
    if raw_key is None:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Stored key preview could not be decrypted (SECRET_KEY changed)",
        )
    await record_audit(
        db,
        actor=admin,
        action="API_KEY_REVEALED",
        entity_type="ApiKey",
        entity_id=api_key.id,
        details={"project_id": project_id, "label": api_key.label},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    _set_no_store(response)
    remaining = max(1, int((reveal_until - now).total_seconds()))
    return ApiKeyRevealResponse(
        id=api_key.id,
        raw_key=raw_key,
        reveal_until=reveal_until,
        reveal_remaining_seconds=remaining,
    )


@router.patch("/{project_id}/keys/{key_id}", response_model=ApiKeyResponse)
async def update_project_key(
    project_id: int,
    key_id: int,
    body: ApiKeyUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyResponse:
    """Update key metadata (label, key_type, allowed_origins, rate_limit_rpm)."""
    await ensure_project_manage(db, user, project_id)
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    data = body.model_dump(exclude_unset=True)
    if "label" in data and data["label"] is not None:
        api_key.label = data["label"].strip()
    if "key_type" in data and data["key_type"] is not None:
        api_key.key_type = data["key_type"]
    if "allowed_origins" in data:
        raw_orig = data["allowed_origins"]
        api_key.allowed_origins = raw_orig.strip() if raw_orig and raw_orig.strip() else None
    if "rate_limit_rpm" in data and data["rate_limit_rpm"] is not None:
        api_key.rate_limit_rpm = data["rate_limit_rpm"]
    await db.commit()
    await db.refresh(api_key)
    return _serialize_key(api_key)


@router.post("/{project_id}/keys/{key_id}/rotate", response_model=ApiKeyCreatedResponse)
async def rotate_project_key(
    project_id: int,
    key_id: int,
    request: Request,
    response: Response,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreatedResponse:
    """Generate a new secret value in-place and open a fresh 48h reveal window."""
    await ensure_project_manage(db, admin, project_id)
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")

    settings = get_settings()
    eff = get_effective_settings(settings)
    raw_key, key_prefix, key_hash = generate_api_key()
    now = datetime.now(timezone.utc)
    api_key.key_prefix = key_prefix
    api_key.key_hash = key_hash
    api_key.encrypted_key = encrypt_secret(raw_key, settings.secret_key)
    api_key.reveal_until = now + timedelta(hours=eff["key_reveal_hours"])
    api_key.is_active = True
    await db.commit()
    await db.refresh(api_key)

    await record_audit(
        db,
        actor=admin,
        action="API_KEY_ROTATED",
        entity_type="ApiKey",
        entity_id=api_key.id,
        details={"project_id": project_id, "label": api_key.label},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    _set_no_store(response)
    base = _serialize_key(api_key, now)
    return ApiKeyCreatedResponse(**base.model_dump(), raw_key=raw_key)


@router.post("/{project_id}/keys/{key_id}/lock", response_model=ApiKeyResponse)
async def lock_project_key_reveal(
    project_id: int,
    key_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyResponse:
    """Immediately erase the encrypted key preview (key itself remains active for ingest)."""
    await ensure_project_manage(db, user, project_id)
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    api_key.encrypted_key = None
    api_key.reveal_until = None
    await db.commit()
    await db.refresh(api_key)
    return _serialize_key(api_key)


@router.post("/{project_id}/keys/{key_id}/revoke", response_model=ApiKeyResponse)
async def revoke_project_key(
    project_id: int,
    key_id: int,
    request: Request,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyResponse:
    await ensure_project_manage(db, admin, project_id)
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    api_key.is_active = False
    api_key.encrypted_key = None
    api_key.reveal_until = None
    await db.commit()
    await db.refresh(api_key)

    settings = get_settings()
    await record_audit(
        db,
        actor=admin,
        action="API_KEY_REVOKED",
        entity_type="ApiKey",
        entity_id=api_key.id,
        details={"project_id": project_id, "label": api_key.label},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    return _serialize_key(api_key)


@router.delete("/{project_id}/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project_key(
    project_id: int,
    key_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await ensure_project_manage(db, user, project_id)
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    await db.delete(api_key)
    await db.commit()


@router.post(
    "/{project_id}/test-event",
    response_model=IngestEventResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def send_project_test_event(
    project_id: int,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IngestEventResponse:
    """Create a synthetic test exception event for verifying TraceBox workflow."""
    await ensure_project_manage(db, admin, project_id)
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    active_key = (
        await db.execute(
            select(ApiKey)
            .where(ApiKey.project_id == project.id, ApiKey.is_active.is_(True))
            .order_by(ApiKey.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if active_key is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Create at least one active API key for this project first",
        )

    now = datetime.now(timezone.utc)
    sample_payload = IngestEventRequest(
        level="error",
        environment="test",
        release="0.2.0",
        platform=project.platform or "python",
        exception_type="TraceBoxTestError",
        message=f"Тестова подія для проєкту {project.name} (ініційована {admin.username})",
        stacktrace=[
            StackFrame(
                filename="site-packages/uvicorn/protocols/http.py",
                function="run_asgi",
                lineno=184,
                in_app=False,
            ),
            StackFrame(
                filename="app/services/diagnostics.py",
                function="trigger_test_event",
                lineno=42,
                context_line='raise TraceBoxTestError("Synthetic verification event")',
                in_app=True,
            ),
        ],
        request={
            "method": "POST",
            "url": f"https://example.local/api/v1/projects/{project.slug}/ping",
            "headers": {"Accept": "application/json", "Authorization": "Bearer secret-sample"},
        },
        user={"username": admin.username, "role": admin.role},
        tags={"synthetic": "true", "project": project.slug},
        breadcrumbs=[
            Breadcrumb(
                timestamp=now,
                category="ui.click",
                message="Admin clicked 'Send Test Error'",
                level="info",
            )
        ],
    )
    return await ingest_event(db=db, api_key=active_key, payload=sample_payload)
