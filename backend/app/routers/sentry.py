from __future__ import annotations

import json
import re
import uuid
import zlib

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.models import ApiKey
from app.services.ingest import ingest_event
from app.services.rate_limiter import rate_limiter
from app.services.security import hash_api_key
from app.services.sentry_adapter import parse_sentry_envelope, sentry_event_to_ingest
from app.services.settings import get_effective_settings

router = APIRouter(prefix="/api", tags=["sentry-ingest"])

_SENTRY_KEY_RE = re.compile(r"sentry_key\s*=\s*([^,\s]+)", re.IGNORECASE)


def _extract_sentry_key(request: Request) -> str | None:
    # 1. X-Sentry-Auth header (standard Python/Go/JS/Flutter SDKs)
    for hdr in ("x-sentry-auth", "authorization"):
        raw = request.headers.get(hdr, "")
        if raw:
            m = _SENTRY_KEY_RE.search(raw)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    # 2. Query parameter ?sentry_key=... (browser SDKs avoiding preflight)
    q_key = request.query_params.get("sentry_key")
    if q_key and q_key.strip():
        return q_key.strip()
    # 3. Direct X-API-Key fallback
    x_key = request.headers.get("x-api-key")
    if x_key and x_key.strip():
        return x_key.strip()
    return None


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


def _parse_allowed_origins(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [_normalize_origin(item) for item in raw.split(",") if item.strip()]


def _decompress_safely(body: bytes, encoding: str, max_bytes: int) -> bytes:
    """Decompress gzip/deflate while strictly enforcing max_bytes to prevent zip bombs."""
    enc = encoding.strip().lower()
    if not enc or enc == "identity":
        if len(body) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Payload exceeds limit of {max_bytes} bytes",
            )
        return body

    if enc == "gzip":
        wbits = 16 + zlib.MAX_WBITS
    elif enc == "deflate":
        wbits = zlib.MAX_WBITS
    else:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported Content-Encoding: {enc}",
        )

    decomp = zlib.decompressobj(wbits)
    try:
        out = decomp.decompress(body, max_bytes + 1)
        if len(out) > max_bytes or decomp.unconsumed_tail:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Decompressed payload exceeds limit of {max_bytes} bytes",
            )
        tail = decomp.flush()
        if len(out) + len(tail) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Decompressed payload exceeds limit of {max_bytes} bytes",
            )
        return out + tail
    except HTTPException:
        raise
    except zlib.error as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid compressed payload",
        ) from exc


async def _authenticate_sentry_request(
    project_id: int,
    request: Request,
    response: Response,
    db: AsyncSession,
) -> tuple[ApiKey, int]:
    settings = get_settings()
    raw_key = _extract_sentry_key(request)
    if not raw_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Sentry authentication key",
        )

    api_key = (
        await db.execute(select(ApiKey).where(ApiKey.key_hash == hash_api_key(raw_key)))
    ).scalar_one_or_none()
    if api_key is None or not api_key.is_active or api_key.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key for this project",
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

    max_body = int(
        get_effective_settings(settings).get("max_event_body_bytes", settings.max_event_body_bytes)
    )
    return api_key, max_body


def _preflight_response(request: Request) -> Response:
    origin = request.headers.get("origin")
    headers = {
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, X-Sentry-Auth, Authorization, X-API-Key, Content-Encoding",
        "Access-Control-Max-Age": "600",
    }
    if origin:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Vary"] = "Origin"
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=headers)


@router.options("/{project_id}/envelope/")
@router.options("/{project_id}/envelope")
@router.options("/{project_id}/store/")
@router.options("/{project_id}/store")
async def sentry_preflight(project_id: int, request: Request) -> Response:
    return _preflight_response(request)


@router.post("/{project_id}/envelope/")
@router.post("/{project_id}/envelope")
async def sentry_envelope_ingest(
    project_id: int,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Sentry v7/v8 Envelope API compatible endpoint (supports gzip/deflate)."""
    api_key, max_body = await _authenticate_sentry_request(project_id, request, response, db)
    raw_body = await request.body()
    if len(raw_body) > max_body:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Payload exceeds limit of {max_body} bytes",
        )
    data = _decompress_safely(raw_body, request.headers.get("content-encoding", ""), max_body)

    try:
        envelope_event_id, raw_events = parse_sentry_envelope(data)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    last_event_id = envelope_event_id or uuid.uuid4().hex
    for idx, raw_ev in enumerate(raw_events):
        try:
            ingest_req = sentry_event_to_ingest(
                raw_ev,
                fallback_event_id=envelope_event_id if idx == 0 else None,
            )
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=exc.errors(),
            ) from exc
        res = await ingest_event(db=db, api_key=api_key, payload=ingest_req)
        last_event_id = res.event_id

    return {"id": last_event_id.replace("-", "")}


@router.post("/{project_id}/store/")
@router.post("/{project_id}/store")
async def sentry_store_ingest(
    project_id: int,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Classic Sentry /store/ JSON API compatible endpoint."""
    api_key, max_body = await _authenticate_sentry_request(project_id, request, response, db)
    raw_body = await request.body()
    if len(raw_body) > max_body:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Payload exceeds limit of {max_body} bytes",
        )
    data = _decompress_safely(raw_body, request.headers.get("content-encoding", ""), max_body)

    try:
        raw_ev = json.loads(data.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Sentry JSON payload",
        ) from exc

    if not isinstance(raw_ev, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sentry payload must be a JSON object",
        )

    try:
        ingest_req = sentry_event_to_ingest(raw_ev)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(),
        ) from exc

    res = await ingest_event(db=db, api_key=api_key, payload=ingest_req)
    return {"id": res.event_id.replace("-", "")}
