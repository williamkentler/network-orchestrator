"""Unified site intent, topology, and power-graph schemas loaded from SITE_DIR."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .capabilities import CapabilitySupport
from .identity import DeviceIdentity


class DeviceRole(StrEnum):
    WAN_MODEM = "wan_modem"
    GATEWAY = "gateway"
    CORE_SWITCH = "core_switch"
    EDGE_SWITCH = "edge_switch"
    UNMANAGED_SWITCH = "unmanaged_switch"
    AV_SWITCH = "av_switch"
    ACCESS_POINT = "access_point"
    CONTROLLER = "controller"
    INTER_BUILDING_LINK = "inter_building_link"
    UPS = "ups"
    SMART_PDU = "smart_pdu"
    CRITICAL_ENDPOINT = "critical_endpoint"
    SERVER = "server"


class LinkMedium(StrEnum):
    OS2_FIBRE = "os2_fibre"
    OM_FIBRE = "om_fibre"
    CAT6A = "cat6a"
    CAT5E_CAT6 = "cat5e_cat6"
    LEGACY_CAT5 = "legacy_cat5"
    POWERLINE = "powerline"
    PTP_60GHZ = "ptp_60ghz"
    PTP_5GHZ = "ptp_5ghz"
    WIFI = "wifi"
    COAX_HFC = "coax_hfc"
    CELLULAR_4G_5G = "cellular_4g_5g"


class DriverConfigSpec(BaseModel):
    """Driver attachment configuration (secrets referenced strictly as ${ENV_VAR})."""

    name: str  # e.g., "omada", "ping_probe", "nut_ups", "passive"
    options: dict[str, Any] = Field(default_factory=dict)


class DeviceSpec(BaseModel):
    """Declarative site description of a device in the topology graph."""

    identity: DeviceIdentity
    role: DeviceRole
    domain: Literal["it", "av_conventional", "av_milan", "wan", "power"] = "it"
    location: str = "main"
    management_ip: str | None = None
    managed_by: str | None = Field(
        default=None,
        description="Optional role_id of the controller/hub managing this device (e.g. omada-controller).",
    )
    operating_mode: str | None = None  # e.g., "router", "bridge", "split_it_av"
    critical_tags: list[str] = Field(default_factory=list)
    driver: DriverConfigSpec = Field(default_factory=lambda: DriverConfigSpec(name="passive"))
    # Small optional quirk/known-limitation overrides when a device cannot be probed directly
    capability_overrides: dict[str, CapabilitySupport] = Field(default_factory=dict)
    notes: str | None = None


class LinkSpec(BaseModel):
    """Directed physical/logical uplink edge: downstream -> upstream."""

    link_id: str
    downstream: str  # role_id
    upstream: str  # role_id
    medium: LinkMedium = LinkMedium.CAT5E_CAT6
    upstream_port: str | None = None
    downstream_port: str | None = None
    vlan_transparent: bool = True
    notes: str | None = None


class PowerLinkSpec(BaseModel):
    """Directed power dependency edge: device -> power source (UPS, PDU, or mains)."""

    device: str  # role_id
    powered_by: str  # role_id of UPS/PDU, or "mains"
    outlet: str | None = None
    poe_from: str | None = None  # optional switch role_id if PoE-powered


class NetworkSegmentSpec(BaseModel):
    """Optional declarative Layer 3 subnet / VLAN segment in topology.yaml."""

    network_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str
    cidr: str | None = None
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    gateway_role_id: str | None = None
    gateway_ip: str | None = None
    dhcp_role_id: str | None = None
    domain: Literal["it", "av_conventional", "av_milan", "wan", "power"] = "it"
    internet_access: Literal["routed", "nat", "air_gapped", "l2_only"] = "routed"
    routable_to: list[str] = Field(default_factory=list)
    member_roles: list[str] = Field(
        default_factory=list,
        description="Optional explicit member role_ids (useful for L2-only or unaddressed segments).",
    )
    notes: str | None = None


class WirelessSsidSpec(BaseModel):
    """Optional declarative wireless SSID for passive/consumer APs whose config cannot be polled."""

    ssid: str
    network_id: str | None = None
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    broadcast_role_ids: list[str] = Field(default_factory=list)
    bands: list[str] = Field(default_factory=list)
    guest_isolated: bool = False
    local_access: Literal["full_lan", "guest_isolated", "air_gapped_local_only"] = "full_lan"
    internet_access: Literal["allowed", "blocked", "unknown"] = "allowed"
    security: str | None = None
    notes: str | None = None


class ProtectedWindowSpec(BaseModel):
    """Recurring live-event/service window protecting critical devices from disruptive changes."""

    name: str
    days: list[str]  # e.g., ["Sun"]
    start_local: str  # HH:MM
    end_local: str  # HH:MM
    protected_tags: list[str] = Field(default_factory=list)


class CriticalGoalSpec(BaseModel):
    """Site-wide capability goal evaluated by the Capability & Bottleneck Engine."""

    goal_id: str
    title: str
    goal_type: Literal[
        "vlan_segmentation",
        "wan_qos",
        "power_resilience",
        "backbone_reliability",
        "cross_provider_ssid",
        "automated_dhcp",
        "wan_failover",
    ]
    scope_domains: list[str] = Field(default_factory=lambda: ["it"])
    target_devices: list[str] = Field(default_factory=list)
    notes: str | None = None


class SiteMetadata(BaseModel):
    """Top-level site configuration from site.yaml."""

    site_id: str
    name: str
    timezone: str = "UTC"
    orchestrator_host_role_id: str | None = None
    protected_windows: list[ProtectedWindowSpec] = Field(default_factory=list)
    goals: list[CriticalGoalSpec] = Field(default_factory=list)


class TopologySpec(BaseModel):
    """Device, network uplink, power graph, and optional Layer 3 subnet definitions from topology.yaml."""

    devices: list[DeviceSpec] = Field(default_factory=list)
    links: list[LinkSpec] = Field(default_factory=list)
    power_links: list[PowerLinkSpec] = Field(default_factory=list)
    networks: list[NetworkSegmentSpec] = Field(default_factory=list)
    ssids: list[WirelessSsidSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def ensure_unique_role_ids(self) -> TopologySpec:
        seen: set[str] = set()
        dupes: list[str] = []
        for dev in self.devices:
            rid = dev.identity.role_id
            if rid in seen:
                dupes.append(rid)
            seen.add(rid)
        if dupes:
            raise ValueError(f"Duplicate device role_id(s) in topology.yaml: {', '.join(sorted(set(dupes)))}")
        return self


class SiteBundle(BaseModel):
    """Combined validated SITE_DIR configuration."""

    site: SiteMetadata
    topology: TopologySpec

    def device_map(self) -> dict[str, DeviceSpec]:
        return {d.identity.role_id: d for d in self.topology.devices}
