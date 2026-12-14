from __future__ import annotations

import time
from collections import defaultdict, deque


class SlidingWindowRateLimiter:
    """Simple per-key in-memory sliding-window (60s) rate limiter."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window = window_seconds
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, key_id: int, limit_rpm: int) -> tuple[bool, int]:
        """Return (is_allowed, retry_after_seconds)."""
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

    def reset(self) -> None:
        self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()
