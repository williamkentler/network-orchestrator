"""Declarative PluginManifest, Error Taxonomy, and Composable Trait Protocols.

RPC-portable & vendor-neutral by design:
- All plugin methods are async (no sync ``cached_clients()`` traps).
- Plugins declare ``api_version``, poll constraints (``supports_burst_mode``,
  ``min_poll_interval_seconds``, ``max_concurrency``), and optional ``config_schema``.
- Plugins emit ``clients`` and deduplicated ``issues`` inside ``ObservationBatch``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from ..models import (
    CapabilityProfile,
    DeviceObservation,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    PluginIssue,
    TransportClass,
)

PLUGIN_API_VERSION = 1


# ----------------------------------------------------------------------
# Canonical Plugin Error Taxonomy
# ----------------------------------------------------------------------
class PluginError(RuntimeError):
    """Base structured error raised by plugins."""

    code: str = "plugin_error"
    retryable: bool = True

    def __init__(
        self,
        message: str,
        *,
        endpoint: str | None = None,
        transport_status: int | None = None,
        raw_payload: Any = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.endpoint = endpoint
        self.transport_status = transport_status
        self.raw_payload = raw_payload
        self.retry_after_seconds = retry_after_seconds


class ConfigError(PluginError):
    code = "config_error"
    retryable = False


class AuthError(PluginError):
    code = "auth_error"
    retryable = False


class RateLimitError(PluginError):
    code = "rate_limit"
    retryable = True


class TransportError(PluginError):
    code = "transport_error"
    retryable = True


class SchemaMismatchError(PluginError):
    code = "schema_mismatch"
    retryable = False


class UnsupportedCapabilityError(PluginError):
    code = "unsupported_capability"
    retryable = False


class LockoutRiskError(PluginError):
    code = "lockout_risk"
    retryable = False


# ----------------------------------------------------------------------
# Manifest & Wire DTOs
# ----------------------------------------------------------------------
class PluginManifest(BaseModel):
    """Static metadata describing a plugin's identity, scope, scheduling limits, and schema."""

    plugin_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_-]*$")
    display_name: str
    version: str = "0.1.0"
    api_version: int = PLUGIN_API_VERSION
    description: str = ""
    quality_tier: DriverQualityTier = DriverQualityTier.BRONZE
    management_scope: ManagementScope = ManagementScope.PASSIVE_TWIN
    transport_class: TransportClass = TransportClass.PASSIVE
    supports_atomic_rollback: bool = False
    is_experimental: bool = False
    supports_burst_mode: bool = True
    default_poll_interval_seconds: int = 30
    min_poll_interval_seconds: int = 2
    default_timeout_seconds: float = 15.0
    max_concurrency: int = 2
    config_schema: dict[str, Any] | None = None
    source: Literal["builtin", "external"] = "builtin"


class PluginDescriptor(PluginManifest):
    """Public typed DTO returned by /api/v1/plugins and MCP."""

    traits: list[str] = Field(default_factory=list)


class ConnectionTestResult(BaseModel):
    """Standardized response for ``BasePlugin.test_connection`` / ``netorch probe``."""

    ok: bool
    plugin_id: str
    role_id: str
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)


class ObservedClient(BaseModel):
    """Vendor-neutral active wired or wireless client reported inside ObservationBatch."""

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
    source_role_id: str | None = None
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ObservedSsid(BaseModel):
    """Vendor-neutral wireless SSID and access/isolation policy emitted inside ObservationBatch."""

    ssid: str
    provider_plugin: str
    source_role_id: str
    broadcast_role_ids: list[str] = Field(default_factory=list)
    bands: list[str] = Field(default_factory=list)
    vlan_id: int | None = None
    guest_isolated: bool = False
    local_access: Literal["full_lan", "guest_isolated", "air_gapped_local_only"] = "full_lan"
    internet_access: Literal["allowed", "blocked", "unknown"] = "allowed"
    security: str | None = None
    hidden: bool = False
    enabled: bool = True
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DiscoveryContext(BaseModel):
    """Extensible input context passed to all DiscoverySource plugins."""

    known_unmodeled_ips: list[tuple[str, str]] = Field(default_factory=list)
    active_probing_allowed: bool = True
    timeout_seconds: float = 5.0


class DiscoveryFact(BaseModel):
    """Vendor-neutral discovery observation emitted by any DiscoverySource plugin."""

    mac_address: str
    ip_address: str | None = None
    hostname: str | None = None
    source_name: str
    arp_state: str | None = None
    http_title: str | None = None
    http_server: str | None = None
    snmp_sys_descr: str | None = None
    lldp_system_name: str | None = None
    lldp_port_id: str | None = None
    suggested_plugin_id: str | None = None
    open_ports: list[int] = Field(default_factory=list)
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ObservationBatch(BaseModel):
    """Normalized batch returned by a StateObserver plugin."""

    observations: list[DeviceObservation] = Field(default_factory=list)
    capabilities: list[CapabilityProfile] = Field(default_factory=list)
    clients: list[ObservedClient] = Field(default_factory=list)
    ssids: list[ObservedSsid] = Field(default_factory=list)
    issues: list[PluginIssue] = Field(default_factory=list)
    raw_error_payload: dict[str, Any] | list[Any] | str | None = None
    error_endpoint: str | None = None
    error_http_status: int | None = None


class ActionSpec(BaseModel):
    """Declarative descriptor for an operational action exposed by an ActionExecutor plugin."""

    action: str
    display_name: str
    description: str = ""
    disrupts_connectivity: bool = False
    lockout_risk: bool = False
    requires_confirmation: bool = True
    params_schema: dict[str, Any] | None = None


class ActionRequest(BaseModel):
    """Guardrailed operational action request (v0.2+ ActionExecutor trait)."""

    role_id: str
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = True


class ActionResult(BaseModel):
    """Outcome of a guardrailed operational action."""

    ok: bool
    summary: str
    dry_run: bool = True
    details: dict[str, Any] = Field(default_factory=dict)


class ResourceDiff(BaseModel):
    """Structured field-level diff entry for UI Plan/Diff review."""

    resource: str
    field: str
    before: Any = None
    after: Any = None


class ChangePlan(BaseModel):
    """Compiled dry-run diff for scoped cross-provider intent (v0.3+ IntentPlanner/Applier)."""

    plan_id: str = Field(default_factory=lambda: f"plan-{uuid.uuid4().hex[:10]}")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    role_id: str
    domain: str
    summary: str
    status: Literal["planned", "approved", "applying", "applied", "failed", "rolled_back"] = "planned"
    base_config_hash: str | None = None
    diffs: list[ResourceDiff] = Field(default_factory=list)
    automated_steps: list[str] = Field(default_factory=list)
    manual_steps: list[str] = Field(default_factory=list)
    disrupts_connectivity: bool = False
    lockout_risk: bool = False
    supports_atomic_rollback: bool = False
    rollback_timeout_seconds: int | None = None


class ApplyResult(BaseModel):
    """Result of executing a ChangePlan via an IntentApplier plugin."""

    plan_id: str
    ok: bool
    summary: str
    requires_confirm: bool = False
    rollback_handle: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class BasePlugin:
    """Minimal base class providing manifest and optional async lifecycle hooks."""

    manifest: PluginManifest

    async def startup(self) -> None:
        """Allocate persistent connection pools or resources when Coordinator starts."""

    async def shutdown(self) -> None:
        """Close persistent HTTP/SSH pools cleanly on Coordinator shutdown."""

    async def test_connection(self, device: DeviceSpec) -> ConnectionTestResult:
        """Standardized connectivity/auth check (override in plugins with credentials/APIs)."""
        return ConnectionTestResult(
            ok=True,
            plugin_id=self.manifest.plugin_id,
            role_id=device.identity.role_id,
            summary=f"{self.manifest.display_name} plugin loaded.",
        )


# ----------------------------------------------------------------------
# Composable Plugin Traits (all async & RPC-portable)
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
class DiscoverySource(Protocol):
    manifest: PluginManifest

    async def collect_facts(self, context: DiscoveryContext) -> list[DiscoveryFact]: ...


@runtime_checkable
class ActionExecutor(Protocol):
    manifest: PluginManifest

    def supported_actions(self) -> list[ActionSpec]: ...

    async def execute_action(
        self, device: DeviceSpec, request: ActionRequest
    ) -> ActionResult: ...


@runtime_checkable
class IntentPlanner(Protocol):
    manifest: PluginManifest

    async def plan_intent(
        self, device: DeviceSpec, domain: str, desired: dict[str, Any]
    ) -> ChangePlan: ...


@runtime_checkable
class IntentApplier(Protocol):
    manifest: PluginManifest

    async def apply_plan(self, device: DeviceSpec, plan: ChangePlan) -> ApplyResult: ...

    async def confirm_plan(self, device: DeviceSpec, apply_result: ApplyResult) -> ApplyResult: ...

    async def rollback_plan(self, device: DeviceSpec, apply_result: ApplyResult) -> ApplyResult: ...


_TRAIT_TABLE: tuple[tuple[str, type[Any]], ...] = (
    ("CapabilityProber", CapabilityProber),
    ("StateObserver", StateObserver),
    ("DiscoverySource", DiscoverySource),
    ("ActionExecutor", ActionExecutor),
    ("IntentPlanner", IntentPlanner),
    ("IntentApplier", IntentApplier),
)


def plugin_traits(plugin: Any) -> list[str]:
    """Return the sorted names of Trait Protocols implemented by ``plugin``."""
    return [name for name, proto in _TRAIT_TABLE if isinstance(plugin, proto)]
