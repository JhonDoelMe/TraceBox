from __future__ import annotations

import hashlib
import re

from app.schemas import IngestEventRequest, StackFrame

_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
)
_IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_HEX_RE = re.compile(r"\b0x[0-9a-f]+\b", re.IGNORECASE)
_NUM_RE = re.compile(r"\b\d+\b")
_WS_RE = re.compile(r"\s+")


def normalize_message(message: str) -> str:
    text = _UUID_RE.sub("<uuid>", message)
    text = _IP_RE.sub("<ip>", text)
    text = _HEX_RE.sub("<hex>", text)
    text = _NUM_RE.sub("<num>", text)
    text = _WS_RE.sub(" ", text).strip().lower()
    return text[:256]


def derive_culprit(payload: IngestEventRequest) -> str | None:
    if payload.culprit:
        return payload.culprit.strip()[:255]
    frames = payload.stacktrace or []
    if not frames:
        return None
    in_app_frames = [f for f in frames if f.in_app]
    target: StackFrame = in_app_frames[-1] if in_app_frames else frames[-1]
    if target.function:
        return f"{target.filename}:{target.function}"[:255]
    return target.filename[:255]


def build_issue_title(payload: IngestEventRequest) -> str:
    first_line = payload.message.strip().splitlines()[0].strip() if payload.message else "Unknown error"
    if payload.exception_type:
        title = f"{payload.exception_type.strip()}: {first_line}"
    else:
        title = first_line
    return title[:255]


def compute_fingerprint(project_id: int, payload: IngestEventRequest) -> str:
    parts: list[str] = [f"p:{project_id}"]

    if payload.fingerprint:
        parts.append("custom")
        parts.extend(part.strip() for part in payload.fingerprint if part and part.strip())
    else:
        exc_type = (payload.exception_type or "Message").strip()
        parts.append(f"t:{exc_type}")

        frames = payload.stacktrace or []
        in_app_frames = [f for f in frames if f.in_app]
        chosen = (in_app_frames or frames)[-3:]
        if chosen:
            for frame in chosen:
                fn = (frame.function or "<anonymous>").strip()
                parts.append(f"f:{frame.filename.strip()}:{fn}")
        else:
            parts.append(f"m:{normalize_message(payload.message)}")

    raw = "|".join(parts).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
