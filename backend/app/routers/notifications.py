from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user
from app.models import Notification, PushSubscription, User, utcnow
from app.schemas import (
    NotificationItem,
    NotificationListResponse,
    PushSubscribeRequest,
    PushTestResponse,
    PushUnsubscribeRequest,
    VapidPublicKeyResponse,
)
from app.services.notifications import (
    dispatch_webpush_to_subscriptions,
    endpoint_hash,
    get_or_create_vapid_keys,
)
from app.services.webhooks import validate_webhook_url

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    limit: int = Query(default=30, ge=1, le=100),
    unread_only: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NotificationListResponse:
    base_q = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        base_q = base_q.where(Notification.is_read.is_(False))

    total = (
        await db.execute(select(func.count(Notification.id)).where(Notification.user_id == user.id))
    ).scalar_one()
    unread_count = (
        await db.execute(
            select(func.count(Notification.id)).where(
                Notification.user_id == user.id,
                Notification.is_read.is_(False),
            )
        )
    ).scalar_one()

    rows = (
        await db.execute(
            base_q.order_by(desc(Notification.created_at), desc(Notification.id)).limit(limit)
        )
    ).scalars().all()
    return NotificationListResponse(
        items=[NotificationItem.model_validate(r) for r in rows],
        unread_count=unread_count,
        total=total,
    )


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_notification_read(
    notification_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    notif = (
        await db.execute(
            select(Notification).where(
                Notification.id == notification_id,
                Notification.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if notif is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    notif.is_read = True
    await db.commit()


@router.post("/read-all")
async def mark_all_notifications_read(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    res = await db.execute(
        update(Notification)
        .where(Notification.user_id == user.id, Notification.is_read.is_(False))
        .values(is_read=True)
    )
    await db.commit()
    return {"marked_read": int(res.rowcount or 0)}


@router.delete("/clear", status_code=status.HTTP_204_NO_CONTENT)
async def clear_notifications(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await db.execute(delete(Notification).where(Notification.user_id == user.id))
    await db.commit()


@router.get("/vapid-public-key", response_model=VapidPublicKeyResponse)
async def get_vapid_public_key(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> VapidPublicKeyResponse:
    pub, _priv = await get_or_create_vapid_keys(db)
    subs_count = (
        await db.execute(select(func.count(PushSubscription.id)).where(PushSubscription.user_id == user.id))
    ).scalar_one()
    return VapidPublicKeyResponse(public_key=pub, subscriptions_count=subs_count)


@router.post("/subscribe", status_code=status.HTTP_201_CREATED)
async def subscribe_push(
    body: PushSubscribeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    ep = body.endpoint.strip()
    try:
        # Validate HTTPS + block private/loopback/link-local/metadata SSRF targets
        ep = await asyncio.to_thread(validate_webhook_url, ep, resolve_dns=False, https_only=True)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    ep_hash = endpoint_hash(ep)
    existing = (
        await db.execute(
            select(PushSubscription).where(
                PushSubscription.user_id == user.id,
                PushSubscription.endpoint_hash == ep_hash,
            )
        )
    ).scalar_one_or_none()
    ua = (request.headers.get("user-agent") or "")[:255] or None
    if existing is None:
        db.add(
            PushSubscription(
                user_id=user.id,
                endpoint=ep,
                endpoint_hash=ep_hash,
                p256dh=body.keys.p256dh.strip(),
                auth=body.keys.auth.strip(),
                user_agent=ua,
                created_at=utcnow(),
            )
        )
    else:
        existing.endpoint = ep
        existing.p256dh = body.keys.p256dh.strip()
        existing.auth = body.keys.auth.strip()
        existing.user_agent = ua
    await db.commit()

    total_subs = (
        await db.execute(select(func.count(PushSubscription.id)).where(PushSubscription.user_id == user.id))
    ).scalar_one()
    return {"subscribed": True, "subscriptions_count": total_subs}


@router.post("/unsubscribe")
async def unsubscribe_push(
    body: PushUnsubscribeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    ep_hash = endpoint_hash(body.endpoint)
    await db.execute(
        delete(PushSubscription).where(
            PushSubscription.user_id == user.id,
            PushSubscription.endpoint_hash == ep_hash,
        )
    )
    await db.commit()
    total_subs = (
        await db.execute(select(func.count(PushSubscription.id)).where(PushSubscription.user_id == user.id))
    ).scalar_one()
    return {"subscribed": False, "subscriptions_count": total_subs}


@router.post("/test-push", response_model=PushTestResponse)
async def send_test_notification(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PushTestResponse:
    title = "🧪 Тестове сповіщення TraceBox"
    body = "Канал сповіщень (Центр сповіщень + Web Push) працює коректно."
    db.add(
        Notification(
            user_id=user.id,
            project_id=None,
            issue_id=None,
            event_type="test",
            level="info",
            title=title,
            body=body,
            is_read=False,
            created_at=utcnow(),
        )
    )
    await db.commit()

    sent, failed = await dispatch_webpush_to_subscriptions(
        db,
        user_ids=[user.id],
        title=title,
        body=body,
        url="/",
        tag="tracebox-test",
    )
    return PushTestResponse(sent=sent, failed=failed, in_app_created=True)
