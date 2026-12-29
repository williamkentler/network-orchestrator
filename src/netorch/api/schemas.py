"""Typed Pydantic v2 HTTP API DTOs for OpenAPI / TypeScript codegen and secret-safe responses.

CRITICAL SECURITY BOUNDARY:
- Raw ``DeviceSpec`` (which holds interpolated runtime driver options) is NEVER serialized
  directly over HTTP. All responses project through ``DevicePublicSpec`` / ``TwinDeviceView``,
  which masks every secret-bearing key via ``redact_data()``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..engine.discovery import DiscoveredDevice
from ..models import (
    CapabilityProfile,
    DeviceIdentity,
    DeviceObservation,
    DeviceRole,
    IncidentEvent,
    LinkSpec,
    PluginIssue,
    PowerLinkSpec,
    SiteMetadata,
)


class HealthResponse(BaseModel):
    """Lightweight liveness/readiness payload returned by ``GET /healthz``."""

    status: Literal["ok"] = "ok"
    version: str
    git_sha: str
    site_id: str
    read_only: bool
    burst_mode: bool
    initial_poll_complete: bool = False
    last_poll_at: datetime | None = None
    revision: int = 0


class DevicePublicSpec(BaseModel):
    """Secret-safe public projection of ``DeviceSpec`` (never contains plaintext credentials)."""

    identity: DeviceIdentity
    role: DeviceRole
    domain: Literal["it", "av_conventional", "av_milan", "wan", "power"] = "it"
    location: str = "main"
    management_ip: str | None = None
    managed_by: str | None = None
    operating_mode: str | None = None
    critical_tags: list[str] = Field(default_factory=list)
    driver_name: str = "passive"
    driver_options: dict[str, Any] = Field(default_factory=dict)
    credentials_configured: bool = False
    notes: str | None = None


class TwinDeviceView(DevicePublicSpec):
    """Device spec enriched with server-computed topology & power graph metadata."""

    ups_protected: bool = False
    upstream_role_ids: list[str] = Field(default_factory=list)
    downstream_role_ids: list[str] = Field(default_factory=list)


class TwinSnapshotResponse(BaseModel):
    """Complete, secret-safe Digital Twin snapshot with freshness metadata."""

    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    revision: int = 0
    last_poll_at: datetime | None = None
    poll_interval_seconds: int = 30
    initial_poll_complete: bool = False
    last_discovery_at: datetime | None = None
    discovery_in_progress: bool = False
    burst_mode: bool = False
    burst_until: datetime | None = None
    site: SiteMetadata
    devices: list[TwinDeviceView]
    links: list[LinkSpec]
    power_links: list[PowerLinkSpec]
    observations: dict[str, DeviceObservation]
    capabilities: dict[str, CapabilityProfile]
    active_issues: list[PluginIssue] = Field(default_factory=list)


class DeviceDetailResponse(BaseModel):
    """Detailed single-device drilldown view for the UI Device Inspector."""

    device: TwinDeviceView
    observation: DeviceObservation | None = None
    capabilities: CapabilityProfile | None = None
    active_issues: list[PluginIssue] = Field(default_factory=list)
    recent_incidents: list[IncidentEvent] = Field(default_factory=list)
    available_metrics: list[str] = Field(default_factory=list)


class DiscoveryResponse(BaseModel):
    """LAN & controller discovery response with freshness metadata."""

    total: int
    unmodeled_count: int
    last_discovery_at: datetime | None = None
    discovery_in_progress: bool = False
    devices: list[DiscoveredDevice]


class TelemetryPoint(BaseModel):
    """Single numeric telemetry point (raw sample or 5-min min/avg/max rollup)."""

    ts: int
    value: float
    min: float | None = None
    max: float | None = None


class TelemetrySeriesResponse(BaseModel):
    """Time-series response backing device sparklines and charts."""

    role_id: str
    metric: str
    resolution: Literal["raw", "5m"]
    hours: int
    points: list[TelemetryPoint]


class BurstModeRequest(BaseModel):
    """Idempotent request body for ``PUT /api/v1/diagnostics/burst``."""

    enabled: bool
    duration_seconds: int | None = Field(default=None, ge=10, le=3600)


class BurstStatusResponse(BaseModel):
    """Current burst-diagnostics polling status."""

    burst_mode: bool
    active_until: datetime | None = None


class FixtureExportResponse(BaseModel):
    """Secret-scrubbed unit-test fixture exported from a captured fault snapshot."""

    fixture_schema_version: int = 1
    incident_id: str
    captured_at: str
    driver_name: str
    endpoint: str | None = None
    http_status: int | None = None
    payload: Any
