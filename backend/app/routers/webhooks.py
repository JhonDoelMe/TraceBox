from __future__ import annotations

import asyncio
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.deps import ensure_project_manage, get_current_user
from app.models import Project, ProjectWebhook, User
from app.schemas import (
    WebhookCreatedResponse,
    WebhookCreateRequest,
    WebhookResponse,
    WebhookTestResponse,
    WebhookUpdateRequest,
)
from app.services.audit import record_audit
from app.services.security import encrypt_secret, resolve_client_ip
from app.services.webhooks import (
    VALID_WEBHOOK_EVENTS,
    send_single_webhook,
    validate_webhook_url,
)

router = APIRouter(prefix="/api/v1/projects", tags=["webhooks"])


def _normalize_events(events: list[str]) -> str:
    cleaned = [e.strip().lower() for e in events if e.strip().lower() in VALID_WEBHOOK_EVENTS]
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one valid event: new_issue, regression",
        )
    return ",".join(dict.fromkeys(cleaned))


def _serialize_webhook(hook: ProjectWebhook) -> WebhookResponse:
    return WebhookResponse(
        id=hook.id,
        project_id=hook.project_id,
        name=hook.name,
        url=hook.url,
        has_secret=bool(hook.secret_encrypted),
        events=[e.strip() for e in hook.events_csv.split(",") if e.strip()],
        is_active=hook.is_active,
        last_status_code=hook.last_status_code,
        last_triggered_at=hook.last_triggered_at,
        created_at=hook.created_at,
    )


@router.get("/{project_id}/webhooks", response_model=list[WebhookResponse])
async def list_project_webhooks(
    project_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[WebhookResponse]:
    await ensure_project_manage(db, user, project_id)
    proj = (await db.execute(select(Project.id).where(Project.id == project_id))).scalar_one_or_none()
    if proj is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    hooks = (
        await db.execute(
            select(ProjectWebhook)
            .where(ProjectWebhook.project_id == project_id)
            .order_by(ProjectWebhook.id.desc())
        )
    ).scalars().all()
    return [_serialize_webhook(h) for h in hooks]


@router.post(
    "/{project_id}/webhooks",
    response_model=WebhookCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project_webhook(
    project_id: int,
    body: WebhookCreateRequest,
    request: Request,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WebhookCreatedResponse:
    await ensure_project_manage(db, admin, project_id)
    proj = (await db.execute(select(Project.id).where(Project.id == project_id))).scalar_one_or_none()
    if proj is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    try:
        validated_url = await asyncio.to_thread(validate_webhook_url, body.url, resolve_dns=True)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    events_csv = _normalize_events(body.events)
    settings = get_settings()
    raw_secret = (body.secret or "").strip() or f"whsec_{secrets.token_urlsafe(24)}"

    hook = ProjectWebhook(
        project_id=project_id,
        name=body.name.strip(),
        url=validated_url,
        secret_encrypted=encrypt_secret(raw_secret, settings.secret_key),
        events_csv=events_csv,
        is_active=True,
    )
    db.add(hook)
    await db.commit()
    await db.refresh(hook)

    await record_audit(
        db,
        actor=admin,
        action="WEBHOOK_CREATED",
        entity_type="ProjectWebhook",
        entity_id=hook.id,
        details={"project_id": project_id, "name": hook.name, "url": hook.url},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )
    return WebhookCreatedResponse(**_serialize_webhook(hook).model_dump(), signing_secret=raw_secret)


@router.patch("/{project_id}/webhooks/{webhook_id}", response_model=WebhookResponse)
async def update_project_webhook(
    project_id: int,
    webhook_id: int,
    body: WebhookUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WebhookResponse:
    await ensure_project_manage(db, user, project_id)
    hook = (
        await db.execute(
            select(ProjectWebhook).where(
                ProjectWebhook.id == webhook_id,
                ProjectWebhook.project_id == project_id,
            )
        )
    ).scalar_one_or_none()
    if hook is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")

    if body.name is not None:
        hook.name = body.name.strip()
    if body.url is not None:
        try:
            hook.url = await asyncio.to_thread(validate_webhook_url, body.url, resolve_dns=True)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if body.events is not None:
        hook.events_csv = _normalize_events(body.events)
    if body.is_active is not None:
        hook.is_active = body.is_active
    await db.commit()
    await db.refresh(hook)
    return _serialize_webhook(hook)


@router.delete("/{project_id}/webhooks/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project_webhook(
    project_id: int,
    webhook_id: int,
    request: Request,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await ensure_project_manage(db, admin, project_id)
    hook = (
        await db.execute(
            select(ProjectWebhook).where(
                ProjectWebhook.id == webhook_id,
                ProjectWebhook.project_id == project_id,
            )
        )
    ).scalar_one_or_none()
    if hook is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")
    name = hook.name
    await db.delete(hook)
    await db.commit()

    settings = get_settings()
    await record_audit(
        db,
        actor=admin,
        action="WEBHOOK_DELETED",
        entity_type="ProjectWebhook",
        entity_id=webhook_id,
        details={"project_id": project_id, "name": name},
        ip_address=resolve_client_ip(request, settings.trusted_proxies),
    )


@router.post("/{project_id}/webhooks/{webhook_id}/test", response_model=WebhookTestResponse)
async def test_project_webhook(
    project_id: int,
    webhook_id: int,
    admin: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WebhookTestResponse:
    await ensure_project_manage(db, admin, project_id)
    hook = (
        await db.execute(
            select(ProjectWebhook).where(
                ProjectWebhook.id == webhook_id,
                ProjectWebhook.project_id == project_id,
            )
        )
    ).scalar_one_or_none()
    if hook is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found")

    sample = {
        "event": "test",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "project_id": project_id,
        "triggered_by": admin.username,
        "message": "TraceBox webhook connectivity verification",
    }
    ok, status_code, error = await send_single_webhook(db, hook, event_type="test", payload=sample)
    return WebhookTestResponse(ok=ok, status_code=status_code, error=error)
