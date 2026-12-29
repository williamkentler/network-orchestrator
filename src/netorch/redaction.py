"""Centralized secret redaction filter.

All public API DTOs, raw API error snapshots, persisted incident text, exported test
fixtures, diagnostic bundles, and MCP outputs MUST pass through ``redact_data`` or
``redact_text`` before hitting disk or leaving the process.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "***REDACTED***"

_SENSITIVE_KEY_PATTERNS = (
    "password",
    "passwd",
    "pwd",
    "pass",
    "psk",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "api_key",
    "authorization",
    "cookie",
    "set_cookie",
    "private_key",
    "privatekey",
    "privkey",
    "ssh_key",
    "community",
    "authkey",
    "auth_key",
    "credential",
    "client_secret",
    "access_token",
    "refresh_token",
)

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)
_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:)([^/\s@]+)(@)")
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic|accesstoken=)\s*([A-Za-z0-9._~+/=-]{6,})")
_JSON_SECRET_RE = re.compile(
    r'(?i)("[^"]*(?:password|passwd|pass|psk|secret|token|api[_-]?key|community|privkey|credential)[^"]*"\s*:\s*")([^"]*)(")'
)
_QUOTED_KV_RE = re.compile(
    r"(?i)\b(password|passwd|psk|secret|token|api[_-]?key|community|ssh_pass)\s*[:=]\s*(['\"])([^'\"]*)\2"
)
_INLINE_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|psk|secret|token|api[_-]?key|community|ssh_pass)\s*[:=]\s*([^'\"\s,;}{]+)"
)


def is_sensitive_key(key: str) -> bool:
    """Return True if a dict key name likely holds a credential or secret."""
    normalized = key.lower().replace("-", "_")
    # Avoid false positives on safe non-secret words containing "pass" like "passthrough" or "bypass"
    if normalized in ("passthrough", "bypass", "ip_passthrough"):
        return False
    return any(pattern in normalized for pattern in _SENSITIVE_KEY_PATTERNS)


def redact_text(text: str) -> str:
    """Scrub PEM keys, URL credentials, bearer tokens, JSON secrets, and inline key=value secrets."""
    scrubbed = _PEM_BLOCK_RE.sub(REDACTED, text)
    scrubbed = _URL_CREDS_RE.sub(rf"\1{REDACTED}\3", scrubbed)
    scrubbed = _JSON_SECRET_RE.sub(rf"\1{REDACTED}\3", scrubbed)
    scrubbed = _QUOTED_KV_RE.sub(rf"\1=\2{REDACTED}\2", scrubbed)
    scrubbed = _BEARER_RE.sub(rf"\1 {REDACTED}", scrubbed)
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
