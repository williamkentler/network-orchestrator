"""Three-tier device identity model.

Separates:
1. ``role_id`` (Logical Role ID, e.g. ``sw-core-01``) — targeted by all policies/intents.
2. ``device_uuid`` — stable internal UUID persisted across renames/history.
3. ``hardware`` (Hardware Anchor: MAC/serial/controller ID) — rebound cleanly on RMA swaps.
"""

from __future__ import annotations

import re
import uuid

from pydantic import BaseModel, Field, field_validator

_MAC_HEX_RE = re.compile(r"^[0-9A-F]{12}$")


def normalize_mac(value: str | None) -> str | None:
    """Normalize a MAC address into canonical uppercase colon-separated form, or None."""
    if value is None:
        return None
    raw = value.strip().upper().replace("-", "").replace(":", "").replace(".", "")
    if not raw:
        return None
    if _MAC_HEX_RE.match(raw):
        return ":".join(raw[i : i + 2] for i in range(0, 12, 2))
    return None


class HardwareAnchor(BaseModel):
    """Physical hardware identifiers that can be rebound when hardware is swapped."""

    mac_address: str | None = None
    serial_number: str | None = None
    controller_device_id: str | None = None
    model: str | None = None
    firmware_version: str | None = None

    @field_validator("mac_address")
    @classmethod
    def _normalize_mac_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper().replace("-", ":")
        return normalize_mac(cleaned) or cleaned or None


class DeviceIdentity(BaseModel):
    """Three-tier identity anchor for any managed, observed, or passive network device."""

    role_id: str = Field(
        ...,
        min_length=2,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
        description="Logical Role ID targeted by policies and topology links (survives RMA).",
    )
    display_name: str
    device_uuid: str = Field(default_factory=lambda: str(uuid.uuid4()))
    hardware: HardwareAnchor = Field(default_factory=HardwareAnchor)
