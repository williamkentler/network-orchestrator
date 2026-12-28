"""Centralized secret redaction filter.

All raw API error snapshots, exported test fixtures, diagnostic bundles, and MCP
outputs MUST pass through ``redact_data`` before hitting disk or leaving the process.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "***REDACTED***"

_SENSITIVE_KEY_PATTERNS = (
    "password",
    "passwd",
    "pwd",
    "psk",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "api_key",
    "authorization",
    "cookie",
    "set-cookie",
    "private_key",
    "privatekey",
    "ssh_key",
    "community",
    "authkey",
    "auth_key",
    "credential",
    "client_secret",
    "access_token",
    "refresh_token",
)

_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_INLINE_SECRET_RE = re.compile(
    r"(?i)(password|passwd|psk|secret|token|api[_-]?key|community)\s*[:=]\s*['\"]?([^'\"\s,;]+)"
)


def is_sensitive_key(key: str) -> bool:
    """Return True if a dict key name likely holds a credential or secret."""
    normalized = key.lower().replace("-", "_")
    return any(pattern in normalized for pattern in _SENSITIVE_KEY_PATTERNS)


def redact_text(text: str) -> str:
    """Scrub bearer tokens and inline key=value secret strings from free text."""
    scrubbed = _BEARER_RE.sub(rf"\1 {REDACTED}", text)
    scrubbed = _INLINE_SECRET_RE.sub(rf"\1={REDACTED}", scrubbed)
    return scrubbed


def redact_data(value: Any, *, key_hint: str | None = None) -> Any:
    """Recursively scrub secrets from dicts, lists, tuples, and strings."""
    if key_hint is not None and is_sensitive_key(key_hint):
        return REDACTED

    if isinstance(value, dict):
        return {
            str(k): (REDACTED if is_sensitive_key(str(k)) else redact_data(v, key_hint=str(k)))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_data(item) for item in value)
    if isinstance(value, str):
        return redact_text(value)
    return value
