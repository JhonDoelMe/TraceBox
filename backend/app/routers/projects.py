from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user, require_admin
from app.models import ApiKey, Issue, Project, User
from app.schemas import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyResponse,
    ProjectCreateRequest,
    ProjectResponse,
    ProjectUpdateRequest,
)
from app.services.security import generate_api_key

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


@router.get("", response_model=list[ProjectResponse])
async def list_projects(
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ProjectResponse]:
    projects = (await db.execute(select(Project).order_by(Project.id.asc()))).scalars().all()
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
        result.append(item)
    return result


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreateRequest,
    _admin: User = Depends(require_admin),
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
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return ProjectResponse.model_validate(project)


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: int,
    body: ProjectUpdateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ProjectResponse:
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
    return ProjectResponse.model_validate(project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> None:
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    await db.delete(project)
    await db.commit()


@router.get("/{project_id}/keys", response_model=list[ApiKeyResponse])
async def list_project_keys(
    project_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[ApiKeyResponse]:
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    keys = (
        await db.execute(
            select(ApiKey).where(ApiKey.project_id == project_id).order_by(ApiKey.id.desc())
        )
    ).scalars().all()
    return [ApiKeyResponse.model_validate(k) for k in keys]


@router.post(
    "/{project_id}/keys",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project_key(
    project_id: int,
    body: ApiKeyCreateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreatedResponse:
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    raw_key, key_prefix, key_hash = generate_api_key()
    api_key = ApiKey(
        project_id=project.id,
        label=body.label.strip(),
        key_prefix=key_prefix,
        key_hash=key_hash,
        key_type=body.key_type,
        allowed_origins=body.allowed_origins.strip() if body.allowed_origins else None,
        rate_limit_rpm=body.rate_limit_rpm,
        is_active=True,
    )
    db.add(api_key)
    await db.commit()
    await db.refresh(api_key)
    resp = ApiKeyCreatedResponse(
        **ApiKeyResponse.model_validate(api_key).model_dump(),
        raw_key=raw_key,
    )
    return resp


@router.post("/{project_id}/keys/{key_id}/revoke", response_model=ApiKeyResponse)
async def revoke_project_key(
    project_id: int,
    key_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyResponse:
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    api_key.is_active = False
    await db.commit()
    await db.refresh(api_key)
    return ApiKeyResponse.model_validate(api_key)


@router.delete("/{project_id}/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project_key(
    project_id: int,
    key_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> None:
    api_key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.project_id == project_id)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    await db.delete(api_key)
    await db.commit()
