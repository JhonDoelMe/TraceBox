from __future__ import annotations

import re

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?(?:[\-.](\d+))?")


def parse_release_version(release: str | None) -> tuple[int, ...] | None:
    """Extract numeric version tuple from strings like '6.6.5', 'v6.6.5', 'app@2.1.0'."""
    if not release:
        return None
    cleaned = release.strip()
    if "@" in cleaned:
        cleaned = cleaned.rsplit("@", 1)[-1]
    m = _SEMVER_RE.search(cleaned)
    if not m:
        return None
    parts = [int(g) for g in m.groups() if g is not None]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def should_trigger_regression(
    *,
    resolved_in_release: str | None,
    incoming_release: str | None,
) -> bool:
    """Return True if an incoming event should reopen a resolved Issue as a regression.

    - If resolved_in_release is not set -> always reopen (classic Sentry behavior).
    - If resolved_in_release IS set (e.g. '6.6.5'):
      - If incoming_release is missing -> do NOT falsely reopen (likely legacy client).
      - If both parse as semver -> reopen ONLY when incoming > resolved_in_release.
      - If non-semver strings -> reopen ONLY when incoming != resolved_in_release.
    """
    if not resolved_in_release or not resolved_in_release.strip():
        return True
    if not incoming_release or not incoming_release.strip():
        return False

    res_ver = parse_release_version(resolved_in_release)
    inc_ver = parse_release_version(incoming_release)
    if res_ver is not None and inc_ver is not None:
        return inc_ver > res_ver

    return incoming_release.strip().lower() != resolved_in_release.strip().lower()
