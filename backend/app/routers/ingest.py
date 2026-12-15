from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.models import ApiKey
from app.schemas import IngestEventRequest, IngestEventResponse
from app.services.ingest import ingest_event
from app.services.rate_limiter import rate_limiter
from app.services.security import hash_api_key
from app.services.settings import get_effective_settings

router = APIRouter(prefix="/api/v1", tags=["ingest"])


def _extract_api_key(request: Request) -> str | None:
    header_key = request.headers.get("x-api-key")
    if header_key and header_key.strip():
        return header_key.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if token:
            return token
    return None


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


def _parse_allowed_origins(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [_normalize_origin(item) for item in raw.split(",") if item.strip()]


@router.options("/ingest")
async def ingest_preflight(request: Request) -> Response:
    origin = request.headers.get("origin")
    headers = {
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, X-API-Key, Authorization",
        "Access-Control-Max-Age": "600",
    }
    if origin:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Vary"] = "Origin"
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=headers)


@router.post(
    "/ingest",
    response_model=IngestEventResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest_endpoint(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> IngestEventResponse:
    settings = get_settings()

    raw_key = _extract_api_key(request)
    if not raw_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing API key",
        )

    key_hash = hash_api_key(raw_key)
    api_key = (
        await db.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
    ).scalar_one_or_none()
    if api_key is None or not api_key.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked API key",
        )

    origin = request.headers.get("origin")
    allowed_origins = _parse_allowed_origins(api_key.allowed_origins)
    if allowed_origins:
        if not origin or _normalize_origin(origin) not in allowed_origins:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Origin not allowed for this API key",
            )
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    elif origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"

    allowed, retry_after = await rate_limiter.allow_async(api_key.id, api_key.rate_limit_rpm)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )

    max_body = int(get_effective_settings(settings).get("max_event_body_bytes", settings.max_event_body_bytes))
    body = await request.body()
    if len(body) > max_body:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Payload exceeds limit of {max_body} bytes",
        )

    try:
        raw_payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        ) from exc

    try:
        payload = IngestEventRequest.model_validate(raw_payload)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(),
        ) from exc

    return await ingest_event(db=db, api_key=api_key, payload=payload)
