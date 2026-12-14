from __future__ import annotations

from app.services.sanitizer import REDACTED, sanitize_string, sanitize_value


def test_sanitize_value_redacts_nested_sensitive_keys() -> None:
    payload = {
        "headers": {
            "Authorization": "Bearer super-secret-jwt",
            "Cookie": "session=abc123",
            "X-API-Key": "tbx_12345678901234567890",
            "User-Agent": "Mozilla/5.0",
        },
        "body": {
            "username": "operator1",
            "password": "my-password",
            "nested": {"access_token": "tok_999", "safe": "ok"},
        },
    }
    cleaned = sanitize_value(payload)
    assert cleaned["headers"]["Authorization"] == REDACTED
    assert cleaned["headers"]["Cookie"] == REDACTED
    assert cleaned["headers"]["X-API-Key"] == REDACTED
    assert cleaned["headers"]["User-Agent"] == "Mozilla/5.0"
    assert cleaned["body"]["username"] == "operator1"
    assert cleaned["body"]["password"] == REDACTED
    assert cleaned["body"]["nested"]["access_token"] == REDACTED
    assert cleaned["body"]["nested"]["safe"] == "ok"


def test_sanitize_string_masks_bearer_and_tbx_keys() -> None:
    msg = "Failed call with Bearer eyJhbGciOiJIUzI1NiJ9.abc and key tbx_abcdefghijklmnopqrstuvwxyz1234"
    cleaned = sanitize_string(msg)
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "tbx_abcdefghijklmnopqrstuvwxyz1234" not in cleaned
    assert REDACTED in cleaned


def test_sanitize_string_truncates_long_text() -> None:
    text = "a" * 5000
    cleaned = sanitize_string(text, max_len=200)
    assert len(cleaned) <= 200
    assert cleaned.endswith("...[TRUNCATED]")
