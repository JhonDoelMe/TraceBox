from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

from app.services.redis_store import get_redis

logger = logging.getLogger("tracebox.rate_limiter")

# Atomic Redis INCR + EXPIRE Lua script so keys can never be stranded without a TTL
_REDIS_INCR_EXPIRE_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
else
    local ttl = redis.call('TTL', KEYS[1])
    if ttl == -1 then
        redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
    end
end
local remaining_ttl = redis.call('TTL', KEYS[1])
return {current, remaining_ttl}
"""

_MAX_INMEM_BUCKETS = 10_000


class SlidingWindowRateLimiter:
    """Per-key sliding-window (60s) rate limiter with optional atomic Redis backend."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window = window_seconds
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def _prune_empty_buckets(self, cutoff: float) -> None:
        stale_keys = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
        for k in stale_keys:
            self._hits.pop(k, None)

    def allow(self, key_id: int, limit_rpm: int) -> tuple[bool, int]:
        """Synchronous in-memory check. Return (is_allowed, retry_after_seconds)."""
        if limit_rpm <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - self._window
        if len(self._hits) >= _MAX_INMEM_BUCKETS:
            self._prune_empty_buckets(cutoff)
        bucket = self._hits[key_id]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit_rpm:
            retry_after = max(1, int(self._window - (now - bucket[0])) + 1)
            return False, retry_after
        bucket.append(now)
        return True, 0

    async def allow_async(self, key_id: int, limit_rpm: int) -> tuple[bool, int]:
        """Uses atomic Redis window counter when available, else in-memory sliding window."""
        if limit_rpm <= 0:
            return True, 0
        redis_client = get_redis()
        if redis_client is not None:
            try:
                window_slot = int(time.time() // 60)
                rkey = f"tracebox:rl:{key_id}:{window_slot}"
                ttl_seconds = int(self._window) + 5
                count, ttl = await redis_client.eval(_REDIS_INCR_EXPIRE_LUA, 1, rkey, ttl_seconds)
                count = int(count)
                ttl = int(ttl) if ttl and int(ttl) > 0 else int(self._window)
                if count > limit_rpm:
                    return False, max(1, ttl)
                return True, 0
            except Exception as exc:
                logger.debug("Redis rate limiter fallback to memory: %s", exc)
        return self.allow(key_id, limit_rpm)

    def reset(self) -> None:
        self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()
