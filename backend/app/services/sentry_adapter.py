from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from app.schemas import Breadcrumb, IngestEventRequest, LevelType, StackFrame

_VALID_LEVELS: frozenset[str] = frozenset({"fatal", "error", "warning", "info", "debug"})


def _normalize_event_id(raw_id: Any) -> str | None:
    if not raw_id:
        return None
    s = str(raw_id).strip()
    try:
        return str(uuid.UUID(s))
    except ValueError:
        return s[:36] or None


def _parse_timestamp(raw_ts: Any) -> datetime | None:
    if raw_ts is None:
        return None
    if isinstance(raw_ts, (int, float)):
        try:
            return datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
        except (ValueError, OSError, OverflowError):
            return None
    if isinstance(raw_ts, str):
        s = raw_ts.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def _normalize_level(raw_level: Any) -> LevelType:
    val = str(raw_level or "error").strip().lower()
    if val == "critical":
        return "fatal"
    if val == "warn":
        return "warning"
    if val in _VALID_LEVELS:
        return val  # type: ignore[return-value]
    return "error"


def _normalize_tags(raw_tags: Any) -> dict[str, str] | None:
    if not raw_tags:
        return None
    result: dict[str, str] = {}
    if isinstance(raw_tags, dict):
        for k, v in raw_tags.items():
            if v is not None:
                result[str(k)[:64]] = str(v)[:256]
    elif isinstance(raw_tags, list):
        for item in raw_tags:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1] is not None:
                result[str(item[0])[:64]] = str(item[1])[:256]
    return result or None


def _extract_frames(raw_frames: Any) -> list[StackFrame]:
    if not isinstance(raw_frames, list):
        return []
    frames: list[StackFrame] = []
    for item in raw_frames[:150]:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or item.get("abs_path") or item.get("module") or "<unknown>")
        fn = item.get("function")
        lineno = item.get("lineno")
        colno = item.get("colno")
        ctx = item.get("context_line")
        in_app = item.get("in_app")
        frames.append(
            StackFrame(
                filename=filename[:512],
                function=str(fn)[:256] if fn else None,
                lineno=int(lineno) if isinstance(lineno, int) and lineno >= 0 else None,
                colno=int(colno) if isinstance(colno, int) and colno >= 0 else None,
                context_line=str(ctx)[:1024] if ctx else None,
                in_app=bool(in_app) if isinstance(in_app, bool) else True,
            )
        )
    return frames


def _extract_breadcrumbs(raw_crumbs: Any) -> list[Breadcrumb] | None:
    items = raw_crumbs.get("values") if isinstance(raw_crumbs, dict) else raw_crumbs
    if not isinstance(items, list):
        return None
    out: list[Breadcrumb] = []
    for item in items[-50:]:
        if not isinstance(item, dict):
            continue
        out.append(
            Breadcrumb(
                timestamp=_parse_timestamp(item.get("timestamp")),
                category=str(item.get("category") or item.get("type") or "default")[:64],
                message=str(item["message"])[:1024] if item.get("message") else None,
                level=_normalize_level(item.get("level") or "info"),
                data=item.get("data") if isinstance(item.get("data"), dict) else None,
            )
        )
    return out or None


def sentry_event_to_ingest(
    raw_event: dict[str, Any],
    *,
    fallback_event_id: str | None = None,
) -> IngestEventRequest:
    """Convert a Sentry event JSON payload into TraceBox's internal IngestEventRequest."""
    event_id = _normalize_event_id(raw_event.get("event_id") or fallback_event_id)
    timestamp = _parse_timestamp(raw_event.get("timestamp"))
    level = _normalize_level(raw_event.get("level"))
    environment = str(raw_event.get("environment") or "production").strip()[:64] or "production"
    release = str(raw_event["release"]).strip()[:64] if raw_event.get("release") else None
    platform = str(raw_event.get("platform") or "other").strip()[:32] or "other"
    culprit = str(raw_event["culprit"]).strip()[:255] if raw_event.get("culprit") else None

    exc_type: str | None = None
    message: str = ""
    frames: list[StackFrame] = []

    exc_block = raw_event.get("exception")
    exc_values = exc_block.get("values") if isinstance(exc_block, dict) else exc_block
    if isinstance(exc_values, list) and exc_values:
        # Sentry stores chained exceptions outermost-first; last item is primary
        primary = next((e for e in reversed(exc_values) if isinstance(e, dict)), None)
        if primary:
            if primary.get("type"):
                exc_type = str(primary["type"])[:128]
            if primary.get("value"):
                message = str(primary["value"])
            st = primary.get("stacktrace")
            if isinstance(st, dict):
                frames = _extract_frames(st.get("frames"))

    if not frames and isinstance(raw_event.get("stacktrace"), dict):
        frames = _extract_frames(raw_event["stacktrace"].get("frames"))

    if not message:
        raw_msg = raw_event.get("message") or raw_event.get("logentry")
        if isinstance(raw_msg, dict):
            message = str(raw_msg.get("formatted") or raw_msg.get("message") or "")
        elif raw_msg:
            message = str(raw_msg)
    if not message:
        message = exc_type or "Sentry event"

    raw_fp = raw_event.get("fingerprint")
    fingerprint: list[str] | None = None
    if isinstance(raw_fp, list):
        cleaned_fp = [str(p)[:128] for p in raw_fp if p and str(p) != "{{ default }}"]
        if cleaned_fp:
            fingerprint = cleaned_fp[:10]

    extra: dict[str, Any] = {}
    if isinstance(raw_event.get("extra"), dict):
        extra.update(raw_event["extra"])
    if isinstance(raw_event.get("contexts"), dict):
        extra.setdefault("contexts", raw_event["contexts"])
    if isinstance(raw_event.get("sdk"), dict):
        extra.setdefault("sdk", raw_event["sdk"])

    return IngestEventRequest(
        event_id=event_id,
        timestamp=timestamp,
        level=level,
        environment=environment,
        release=release,
        platform=platform,
        exception_type=exc_type,
        message=message[:8192],
        culprit=culprit,
        fingerprint=fingerprint,
        stacktrace=frames or None,
        request=raw_event.get("request") if isinstance(raw_event.get("request"), dict) else None,
        user=raw_event.get("user") if isinstance(raw_event.get("user"), dict) else None,
        tags=_normalize_tags(raw_event.get("tags")),
        extra=extra or None,
        breadcrumbs=_extract_breadcrumbs(raw_event.get("breadcrumbs")),
    )


def parse_sentry_envelope(raw_bytes: bytes) -> tuple[str | None, list[dict[str, Any]]]:
    """Parse Sentry Envelope wire format and return (envelope_event_id, list_of_event_dicts)."""
    pos = 0
    total = len(raw_bytes)

    def _read_line() -> bytes | None:
        nonlocal pos
        if pos >= total:
            return None
        nl = raw_bytes.find(b"\n", pos)
        if nl == -1:
            line = raw_bytes[pos:]
            pos = total
        else:
            line = raw_bytes[pos:nl]
            pos = nl + 1
        return line.rstrip(b"\r")

    header_line = _read_line()
    if not header_line:
        raise ValueError("Empty Sentry envelope")

    try:
        env_header = json.loads(header_line.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid Sentry envelope header JSON") from exc

    if not isinstance(env_header, dict):
        raise ValueError("Sentry envelope header must be a JSON object")

    envelope_event_id = _normalize_event_id(env_header.get("event_id"))
    events: list[dict[str, Any]] = []

    while pos < total:
        # Skip blank lines between items
        if raw_bytes[pos : pos + 1] in (b"\n", b"\r"):
            pos += 1
            continue

        item_header_line = _read_line()
        if not item_header_line:
            break
        try:
            item_header = json.loads(item_header_line.decode("utf-8"))
        except Exception as exc:
            raise ValueError("Invalid Sentry envelope item header JSON") from exc
        if not isinstance(item_header, dict):
            continue

        item_type = str(item_header.get("type") or "").lower()
        item_len = item_header.get("length")

        if isinstance(item_len, int) and item_len >= 0:
            payload_bytes = raw_bytes[pos : pos + item_len]
            pos += item_len
            if pos < total and raw_bytes[pos : pos + 1] == b"\r":
                pos += 1
            if pos < total and raw_bytes[pos : pos + 1] == b"\n":
                pos += 1
        else:
            payload_bytes = _read_line() or b""

        if item_type == "event" and payload_bytes:
            try:
                parsed_ev = json.loads(payload_bytes.decode("utf-8"))
            except Exception as exc:
                raise ValueError("Invalid Sentry event JSON inside envelope") from exc
            if isinstance(parsed_ev, dict):
                events.append(parsed_ev)

    return envelope_event_id, events
