"""Declarative PluginManifest and six composable Trait Protocols.

Instead of forcing every vendor driver into a fat lowest-common-denominator base class,
each plugin declares a ``PluginManifest`` and implements only the Traits that honestly
apply to its hardware and transport reliability tier.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from ..models import (
    CapabilityProfile,
    DeviceObservation,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    TransportClass,
)


class PluginManifest(BaseModel):
    """Static metadata describing a plugin's identity, scope, and quality tier."""

    plugin_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_-]*$")
    display_name: str
    version: str = "0.1.0"
    description: str = ""
    quality_tier: DriverQualityTier = DriverQualityTier.BRONZE
    management_scope: ManagementScope = ManagementScope.PASSIVE_TWIN
    transport_class: TransportClass = TransportClass.PASSIVE
    supports_atomic_rollback: bool = False
    is_experimental: bool = False
    source: Literal["builtin", "external"] = "builtin"


class ObservedClient(BaseModel):
    """Vendor-neutral active wired or wireless client reported by any ClientSource plugin."""

    mac_address: str
    ip_address: str | None = None
    name: str | None = None
    wireless: bool = False
    ssid: str | None = None
    ap_name: str | None = None
    switch_name: str | None = None
    switch_mac: str | None = None
    port: int | None = None
    vlan_id: int | None = None
    signal_level: int | None = None
    uptime_seconds: int | None = None
    active: bool = True
    source_plugin: str = "unknown"


class DiscoveryFact(BaseModel):
    """Vendor-neutral discovery observation emitted by any DiscoverySource plugin."""

    mac_address: str
    ip_address: str | None = None
    hostname: str | None = None
    source_name: str  # e.g. "local_arp", "http_banner", "snmp_sysdescr", "lldp"
    arp_state: str | None = None
    http_title: str | None = None
    http_server: str | None = None
    snmp_sys_descr: str | None = None
    open_ports: list[int] = Field(default_factory=list)
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ObservationBatch(BaseModel):
    """Normalized batch returned by a StateObserver plugin."""

    observations: list[DeviceObservation] = Field(default_factory=list)
    capabilities: list[CapabilityProfile] = Field(default_factory=list)
    clients: list[ObservedClient] = Field(default_factory=list)
    raw_error_payload: dict[str, Any] | list[Any] | str | None = None
    error_endpoint: str | None = None
    error_http_status: int | None = None


class ActionRequest(BaseModel):
    """Guardrailed operational action request (v0.2+ ActionExecutor trait)."""

    role_id: str
    action: str  # e.g., "poe.cycle", "pdu.cycle", "device.reboot"
    params: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = True


class ActionResult(BaseModel):
    """Outcome of a guardrailed operational action."""

    ok: bool
    summary: str
    dry_run: bool = True
    details: dict[str, Any] = Field(default_factory=dict)


class ChangePlan(BaseModel):
    """Compiled dry-run diff for scoped cross-provider intent (v0.3+ IntentPlanner trait)."""

    role_id: str
    domain: str
    summary: str
    automated_steps: list[str] = Field(default_factory=list)
    manual_steps: list[str] = Field(default_factory=list)
    lockout_risk: bool = False
    supports_atomic_rollback: bool = False


class BasePlugin:
    """Minimal base class providing a declarative ``manifest``."""

    manifest: PluginManifest


# ----------------------------------------------------------------------
# Six Composable Plugin Traits (runtime-checkable Protocols)
# ----------------------------------------------------------------------
@runtime_checkable
class CapabilityProber(Protocol):
    manifest: PluginManifest

    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]: ...


@runtime_checkable
class StateObserver(Protocol):
    manifest: PluginManifest

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> ObservationBatch: ...


@runtime_checkable
class ClientSource(Protocol):
    manifest: PluginManifest

    def cached_clients(self) -> list[ObservedClient]: ...


@runtime_checkable
class DiscoverySource(Protocol):
    manifest: PluginManifest

    async def collect_facts(
        self,
        *,
        known_ips_to_probe: list[tuple[str, str]] | None = None,
        probe_banners: bool = True,
    ) -> list[DiscoveryFact]: ...


@runtime_checkable
class ActionExecutor(Protocol):
    manifest: PluginManifest

    async def execute_action(
        self, device: DeviceSpec, request: ActionRequest
    ) -> ActionResult: ...


@runtime_checkable
class IntentPlanner(Protocol):
    manifest: PluginManifest

    async def plan_intent(
        self, device: DeviceSpec, domain: str, desired: dict[str, Any]
    ) -> ChangePlan: ...


_TRAIT_TABLE: tuple[tuple[str, type[Any]], ...] = (
    ("CapabilityProber", CapabilityProber),
    ("StateObserver", StateObserver),
    ("ClientSource", ClientSource),
    ("DiscoverySource", DiscoverySource),
    ("ActionExecutor", ActionExecutor),
    ("IntentPlanner", IntentPlanner),
)


def plugin_traits(plugin: Any) -> list[str]:
    """Return the sorted names of Trait Protocols implemented by ``plugin``."""
    return [name for name, proto in _TRAIT_TABLE if isinstance(plugin, proto)]
