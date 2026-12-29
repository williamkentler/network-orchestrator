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


class Layer3MemberNode(BaseModel):
    """Modeled device participating in a Layer 3 network / VLAN segment."""

    role_id: str
    display_name: str
    role: DeviceRole
    ip_address: str | None = None
    status: Literal["up", "degraded", "down", "unknown"] = "unknown"
    is_gateway: bool = False
    is_dhcp: bool = False
    is_multi_homed: bool = False
    interface_label: str | None = None


class Layer3ClientSummary(BaseModel):
    """Active client observed inside a Layer 3 subnet / VLAN."""

    mac_address: str
    ip_address: str | None = None
    name: str | None = None
    wireless: bool = False
    ssid: str | None = None
    switch_name: str | None = None
    port: int | None = None
    vlan_id: int | None = None
    modeled_role_id: str | None = None


class Layer3SsidView(BaseModel):
    """Logical wireless SSID projected onto its Layer 3 subnet & isolation boundary."""

    ssid: str
    network_id: str | None = None
    vlan_id: int | None = None
    provider_plugin: str = "declared"
    broadcast_role_ids: list[str] = Field(default_factory=list)
    bands: list[str] = Field(default_factory=list)
    guest_isolated: bool = False
    local_access: Literal["full_lan", "guest_isolated", "air_gapped_local_only"] = "full_lan"
    internet_access: Literal["allowed", "blocked", "unknown"] = "allowed"
    security: str | None = None
    hidden: bool = False
    client_count: int = 0
    inferred: bool = False
    notes: str | None = None


class Layer3NetworkView(BaseModel):
    """Logical Layer 3 subnet / VLAN container rendered in the L3 Diagram."""

    network_id: str
    name: str
    cidr: str | None = None
    vlan_id: int | None = None
    domain: Literal["it", "av_conventional", "av_milan", "wan", "power"] = "it"
    internet_access: Literal["routed", "nat", "air_gapped", "l2_only"] = "routed"
    gateway_role_id: str | None = None
    gateway_ip: str | None = None
    dhcp_role_id: str | None = None
    inferred: bool = False
    members: list[Layer3MemberNode] = Field(default_factory=list)
    ssids: list[Layer3SsidView] = Field(default_factory=list)
    clients: list[Layer3ClientSummary] = Field(default_factory=list)
    client_count: int = 0
    notes: str | None = None


class Layer3RouteEdge(BaseModel):
    """Logical Layer 3 routing, NAT, uplink, or dual-homed relationship between segments."""

    edge_id: str
    source_id: str  # network_id or "internet"
    target_id: str  # network_id or "internet"
    via_role_id: str | None = None
    route_type: Literal["uplink", "nat", "routed", "air_gapped", "dual_homed"] = "routed"
    label: str = ""


class Layer3TopologyResponse(BaseModel):
    """Complete Layer 3 / VLAN & Wireless SSID topology projection for the L3 Diagram."""

    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    revision: int = 0
    networks: list[Layer3NetworkView] = Field(default_factory=list)
    ssids: list[Layer3SsidView] = Field(default_factory=list)
    routes: list[Layer3RouteEdge] = Field(default_factory=list)
    multi_homed_roles: list[str] = Field(default_factory=list)

