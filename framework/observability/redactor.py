"""Secret and PII redaction for trace payloads and logs."""

import re
from collections.abc import Iterable
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_FRAGMENTS = (
    "api_key",
    "apikey",
    "secret",
    "token",
    "password",
    "passwd",
    "authorization",
    "auth_header",
    "cookie",
    "credential",
    "private_key",
)

_SECRET_VALUE_PATTERNS = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"\b(gsk_[A-Za-z0-9]{10,})\b"),
    re.compile(r"\b(sk-[A-Za-z0-9\-_]{10,})\b"),
)


def redact_string(value: str) -> str:
    """Mask known credential patterns inside string values."""
    result = value
    result = _SECRET_VALUE_PATTERNS[0].sub(rf"\1{REDACTED}", result)
    result = _SECRET_VALUE_PATTERNS[1].sub(REDACTED, result)
    result = _SECRET_VALUE_PATTERNS[2].sub(REDACTED, result)
    return result


def _is_sensitive_key(key: str, extra_keys: set[str]) -> bool:
    lowered = key.lower()
    if lowered in extra_keys:
        return True
    return any(frag in lowered for frag in _SENSITIVE_KEY_FRAGMENTS)


def redact_payload(
    data: Any,
    extra_secret_keys: Iterable[str] = (),
) -> Any:
    """Recursively redact sensitive keys and token patterns from structured payloads."""
    extra = {k.lower() for k in extra_secret_keys}
    if isinstance(data, dict):
        return {
            k: (REDACTED if _is_sensitive_key(str(k), extra) else redact_payload(v, extra))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [redact_payload(item, extra) for item in data]
    if isinstance(data, tuple):
        return [redact_payload(item, extra) for item in data]
    if isinstance(data, str):
        return redact_string(data)
    return data
