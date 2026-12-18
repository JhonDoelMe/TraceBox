from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("tracebox.redis")

_redis_client: Any = None
_redis_status: str = "disabled"  # disabled | connected | fallback


async def init_redis(redis_url: str) -> str:
    global _redis_client, _redis_status
    url = (redis_url or "").strip()
    if not url:
        _redis_client = None
        _redis_status = "disabled"
        return _redis_status
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(url, decode_responses=True, socket_connect_timeout=2.0)
        await client.ping()
        _redis_client = client
        _redis_status = "connected"
        logger.info("Connected to optional Redis backend.")
    except Exception as exc:
        logger.warning("Redis configured but unreachable (%s); falling back to DB/memory.", exc)
        _redis_client = None
        _redis_status = "fallback"
    return _redis_status


async def close_redis() -> None:
    global _redis_client, _redis_status
    if _redis_client is not None:
        try:
            await _redis_client.aclose()
        except Exception as exc:
            logger.debug("Redis close error ignored: %s", exc)
    _redis_client = None
    _redis_status = "disabled"


def get_redis() -> Any:
    return _redis_client


def get_redis_status() -> str:
    return _redis_status
