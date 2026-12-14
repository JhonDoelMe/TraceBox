from __future__ import annotations

from app.schemas import IngestEventRequest, StackFrame
from app.services.fingerprint import compute_fingerprint, derive_culprit, normalize_message


def test_normalize_message_replaces_dynamic_tokens() -> None:
    m1 = normalize_message("User 42 failed at 192.168.1.10 id=550e8400-e29b-41d4-a716-446655440000")
    m2 = normalize_message("User 999 failed at 10.0.0.5 id=11111111-2222-3333-4444-555555555555")
    assert m1 == m2


def test_fingerprint_groups_same_in_app_stacktrace() -> None:
    ev1 = IngestEventRequest(
        exception_type="ZeroDivisionError",
        message="division by zero (run 101)",
        stacktrace=[
            StackFrame(filename="/usr/lib/fastapi/routing.py", function="app", in_app=False),
            StackFrame(filename="app/services/fuel.py", function="calc_rate", lineno=42, in_app=True),
        ],
    )
    ev2 = IngestEventRequest(
        exception_type="ZeroDivisionError",
        message="division by zero (run 202)",
        stacktrace=[
            StackFrame(filename="/usr/lib/fastapi/routing.py", function="app", in_app=False),
            StackFrame(filename="app/services/fuel.py", function="calc_rate", lineno=45, in_app=True),
        ],
    )
    assert compute_fingerprint(1, ev1) == compute_fingerprint(1, ev2)
    assert compute_fingerprint(1, ev1) != compute_fingerprint(2, ev1)
    assert derive_culprit(ev1) == "app/services/fuel.py:calc_rate"


def test_custom_fingerprint_overrides_default() -> None:
    ev1 = IngestEventRequest(message="Error A", fingerprint=["billing", "timeout"])
    ev2 = IngestEventRequest(message="Completely different", fingerprint=["billing", "timeout"])
    assert compute_fingerprint(1, ev1) == compute_fingerprint(1, ev2)
