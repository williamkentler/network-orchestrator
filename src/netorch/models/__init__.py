"""Canonical Pydantic v2 models for network-orchestrator."""

from .capabilities import (
    AssuranceLevel,
    CapabilityProfile,
    CapabilitySupport,
    DriverQualityTier,
    ManagementScope,
    TransportClass,
)
from .identity import DeviceIdentity, HardwareAnchor
from .telemetry import (
    BottleneckFinding,
    DeviceObservation,
    FaultSnapshot,
    IncidentEvent,
    SinceLastVisitSummary,
    TelemetrySample,
    WhatIfUpgrade,
)
from .topology import (
    CriticalGoalSpec,
    DeviceRole,
    DeviceSpec,
    DriverConfigSpec,
    LinkMedium,
    LinkSpec,
    PowerLinkSpec,
    ProtectedWindowSpec,
    SiteBundle,
    SiteMetadata,
    TopologySpec,
)

__all__ = [
    "AssuranceLevel",
    "BottleneckFinding",
    "CapabilityProfile",
    "CapabilitySupport",
    "CriticalGoalSpec",
    "DeviceIdentity",
    "DeviceObservation",
    "DeviceRole",
    "DeviceSpec",
    "DriverConfigSpec",
    "DriverQualityTier",
    "FaultSnapshot",
    "HardwareAnchor",
    "IncidentEvent",
    "LinkMedium",
    "LinkSpec",
    "ManagementScope",
    "PowerLinkSpec",
    "ProtectedWindowSpec",
    "SinceLastVisitSummary",
    "SiteBundle",
    "SiteMetadata",
    "TelemetrySample",
    "TopologySpec",
    "TransportClass",
    "WhatIfUpgrade",
]
