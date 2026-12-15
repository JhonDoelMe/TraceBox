from __future__ import annotations

import time
from collections import defaultdict, deque

from app.services.redis_store import get_redis


class SlidingWindowRateLimiter:
    """Per-key sliding-window (60s) rate limiter with optional Redis acceleration."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window = window_seconds
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, key_id: int, limit_rpm: int) -> tuple[bool, int]:
        """Synchronous in-memory check. Return (is_allowed, retry_after_seconds)."""
        if limit_rpm <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - self._window
        bucket = self._hits[key_id]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit_rpm:
            retry_after = max(1, int(self._window - (now - bucket[0])) + 1)
            return False, retry_after
        bucket.append(now)
        return True, 0

    async def allow_async(self, key_id: int, limit_rpm: int) -> tuple[bool, int]:
        """Uses Redis fixed/rolling minute counter when available, else in-memory."""
        if limit_rpm <= 0:
            return True, 0
        redis_client = get_redis()
        if redis_client is not None:
            try:
                window_slot = int(time.time() // 60)
                rkey = f"tracebox:rl:{key_id}:{window_slot}"
                count = await redis_client.incr(rkey)
                if count == 1:
                    await redis_client.expire(rkey, 65)
                if count > limit_rpm:
                    ttl = await redis_client.ttl(rkey)
                    return False, max(1, int(ttl if ttl and ttl > 0 else 60))
                return True, 0
            except Exception:
                pass
        return self.allow(key_id, limit_rpm)

    def reset(self) -> None:
        self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()
