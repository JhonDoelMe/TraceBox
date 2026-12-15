from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import require_admin
from app.models import User
from app.schemas import InstanceSettingsResponse, InstanceSettingsUpdateRequest
from app.services.settings import (
    get_effective_settings,
    load_instance_settings,
    save_instance_settings,
)

router = APIRouter(prefix="/api/v1", tags=["settings"])


@router.get("/public-config", response_model=InstanceSettingsResponse)
async def get_public_config(
    db: AsyncSession = Depends(get_db),
) -> InstanceSettingsResponse:
    """Public instance branding and policy metadata (no secrets, works before login)."""
    await load_instance_settings(db)
    return InstanceSettingsResponse(**get_effective_settings())


@router.get("/settings", response_model=InstanceSettingsResponse)
async def get_admin_settings(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> InstanceSettingsResponse:
    await load_instance_settings(db)
    return InstanceSettingsResponse(**get_effective_settings())


@router.put("/settings", response_model=InstanceSettingsResponse)
async def update_admin_settings(
    body: InstanceSettingsUpdateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> InstanceSettingsResponse:
    updates = body.model_dump(exclude_unset=True)
    updated = await save_instance_settings(db, updates)
    return InstanceSettingsResponse(**updated)
