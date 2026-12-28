"""Runtime-probed capability, assurance, and driver quality models."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class DriverQualityTier(StrEnum):
    """Home Assistant–inspired machine-checkable driver quality scale."""

    BRONZE = "bronze"  # Observe & probe
    SILVER = "silver"  # Safe operational actions + error taxonomy
    GOLD = "gold"  # Auto-discovery + pre-flight + backup-before-write
    PLATINUM = "platinum"  # Atomic rollback + streaming telemetry


class ManagementScope(StrEnum):
    CONTROLLER_HUB = "controller_hub"
    STANDALONE_DEVICE = "standalone_device"
    PASSIVE_TWIN = "passive_twin"
    INFRA_SENSOR = "infra_sensor"


class TransportClass(StrEnum):
    LOCAL_API = "local_api"
    LOCAL_RPC = "local_rpc"
    LOCAL_POLLING = "local_polling"
    SNMP_READONLY = "snmp_readonly"
    ICMP_PROBE = "icmp_probe"
    CLOUD_API = "cloud_api"
    EXPERIMENTAL_SCRAPER = "experimental_scraper"
    PASSIVE = "passive"


class AssuranceLevel(StrEnum):
    """Honest confidence badge for observed data and capability assessments."""

    VERIFIED = "verified"  # Probed directly via official API / RPC / NUT
    INFERRED = "inferred"  # Derived from ICMP, ARP, uptime, or topology
    BEST_EFFORT = "best_effort"  # Legacy / manual / quirk-declared


class CapabilitySupport(BaseModel):
    """Support status for a single named capability on a device."""

    level: Literal["full", "partial", "read_only", "none", "unknown"] = "unknown"
    assurance: AssuranceLevel = AssuranceLevel.INFERRED
    limit: int | None = None
    note: str | None = None


class CapabilityProfile(BaseModel):
    """Runtime-probed (plus optional quirk-override) capabilities for a device."""

    role_id: str
    driver_name: str
    quality_tier: DriverQualityTier = DriverQualityTier.BRONZE
    management_scope: ManagementScope = ManagementScope.PASSIVE_TWIN
    transport_class: TransportClass = TransportClass.PASSIVE
    operating_mode: str | None = None  # e.g., "router", "bridge", "controller_adopted"
    atomic_rollback: bool = False
    probed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    capabilities: dict[str, CapabilitySupport] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)

    def support_for(self, capability_key: str) -> CapabilitySupport:
        return self.capabilities.get(capability_key, CapabilitySupport())
