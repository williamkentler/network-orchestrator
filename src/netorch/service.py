"""Shared OrchestratorService facade unifying FastAPI, HTTP /mcp, and stdio MCP.

Guarantees a single, secret-safe, typed contract across every external surface:
- Projects ``DeviceSpec`` -> ``TwinDeviceView`` with ``driver.options`` redacted.
- Computes topology graph metadata (``ups_protected``, upstream/downstream lists) once on the server.
- Exposes bounded queries for telemetry, incidents, discovery, bottlenecks, and burst mode.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from . import __version__
from .api.schemas import (
    BurstStatusResponse,
    DeviceDetailResponse,
    DiscoveryResponse,
    FixtureExportResponse,
    HealthResponse,
    Layer3TopologyResponse,
    TelemetryPoint,
    TelemetrySeriesResponse,
    TwinDeviceView,
    TwinSnapshotResponse,
)
from .engine import OrchestratorCoordinator
from .engine.bottleneck import TopologyGraph
from .engine.layer3 import build_layer3_topology
from .models import (
    BottleneckFinding,
    DeviceSpec,
    FaultSnapshot,
    IncidentEvent,
    PluginIssue,
    SinceLastVisitSummary,
)
from .plugins import ObservedClient, PluginDescriptor
from .redaction import redact_data

_CREDENTIAL_KEY_FRAGMENTS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "privkey",
    "psk",
    "passphrase",
    "community",
)


def _has_configured_credentials(options: dict[str, object]) -> bool:
    for key, val in options.items():
        lowered = str(key).lower()
        if (
            any(frag in lowered for frag in _CREDENTIAL_KEY_FRAGMENTS)
            and isinstance(val, str)
            and val.strip()
        ):
            return True
    return False


def project_public_device(device: DeviceSpec, graph: TopologyGraph) -> TwinDeviceView:
    """Build a secret-safe ``TwinDeviceView`` from an internal ``DeviceSpec``."""
    rid = device.identity.role_id
    safe_options = redact_data(device.driver.options)
    return TwinDeviceView(
        identity=device.identity,
        role=device.role,
        domain=device.domain,
        location=device.location,
        management_ip=device.management_ip,
        managed_by=device.managed_by,
        operating_mode=device.operating_mode,
        critical_tags=list(device.critical_tags),
        driver_name=device.driver.name,
        driver_options=safe_options if isinstance(safe_options, dict) else {},
        credentials_configured=_has_configured_credentials(device.driver.options),
        notes=device.notes,
        ups_protected=graph.is_ups_protected(rid),
        upstream_role_ids=graph.upstream_of(rid),
        downstream_role_ids=graph.downstream_of(rid),
    )


class OrchestratorService:
    """Single facade serving REST API, HTTP MCP, and stdio MCP."""

    def __init__(
        self,
        coordinator: OrchestratorCoordinator,
        *,
        git_sha: str = "unknown",
    ) -> None:
        self.coordinator = coordinator
        self.git_sha = git_sha

    @property
    def graph(self) -> TopologyGraph:
        return self.coordinator.bottleneck_engine.graph

    def health(self) -> HealthResponse:
        return HealthResponse(
            status="ok",
            version=__version__,
            git_sha=self.git_sha,
            site_id=self.coordinator.bundle.site.site_id,
            read_only=self.coordinator.settings.read_only,
            burst_mode=self.coordinator.burst_mode_active,
            initial_poll_complete=self.coordinator.initial_poll_complete,
            last_poll_at=self.coordinator.last_poll_at,
            revision=self.coordinator.revision,
        )

    def summary(self, *, hours: int = 168) -> SinceLastVisitSummary:
        bounded = max(1, min(2160, hours))
        return self.coordinator.since_last_visit(hours=bounded)

    def twin_snapshot(self) -> TwinSnapshotResponse:
        c = self.coordinator
        g = self.graph
        devices = [project_public_device(d, g) for d in c.bundle.topology.devices]
        return TwinSnapshotResponse(
            generated_at=datetime.now(UTC),
            revision=c.revision,
            last_poll_at=c.last_poll_at,
            poll_interval_seconds=c.current_poll_interval_seconds,
            initial_poll_complete=c.initial_poll_complete,
            last_discovery_at=c.last_discovery_at,
            discovery_in_progress=c.discovery_in_progress,
            burst_mode=c.burst_mode_active,
            burst_until=c.burst_until,
            site=c.bundle.site,
            devices=devices,
            links=list(c.bundle.topology.links),
            power_links=list(c.bundle.topology.power_links),
            observations=dict(c.recorder.observations),
            capabilities=dict(c.recorder.capabilities),
            active_issues=list(c.recorder.active_issues.values()),
        )

    def layer3_topology(self) -> Layer3TopologyResponse:
        c = self.coordinator
        return build_layer3_topology(
            c.bundle,
            c.recorder.observations,
            c.active_clients(),
            c.active_ssids(),
            revision=c.revision,
        )

    def device_detail(
        self,
        role_id: str,
        *,
        incident_hours: int = 168,
    ) -> DeviceDetailResponse | None:
        dev = self.coordinator.bundle.device_map().get(role_id)
        if dev is None:
            return None
        bounded_hours = max(1, min(2160, incident_hours))
        rec = self.coordinator.recorder
        return DeviceDetailResponse(
            device=project_public_device(dev, self.graph),
            observation=rec.observations.get(role_id),
            capabilities=rec.capabilities.get(role_id),
            active_issues=[iss for iss in rec.active_issues.values() if iss.role_id == role_id],
            recent_incidents=rec.list_incidents(
                since_hours=bounded_hours, limit=50, role_id=role_id
            ),
            available_metrics=rec.list_available_metrics(role_id),
        )

    def bottlenecks(self) -> list[BottleneckFinding]:
        return self.coordinator.bottlenecks()

    def clients(self) -> list[ObservedClient]:
        return self.coordinator.active_clients()

    def plugins(self) -> list[PluginDescriptor]:
        return self.coordinator.plugins.list_descriptors()

    def active_issues(self) -> list[PluginIssue]:
        return list(self.coordinator.recorder.active_issues.values())

    def discovery(self) -> DiscoveryResponse:
        items = list(self.coordinator.discovery_engine.last_results)
        return DiscoveryResponse(
            total=len(items),
            unmodeled_count=sum(1 for d in items if not d.is_modeled),
            last_discovery_at=self.coordinator.last_discovery_at,
            discovery_in_progress=self.coordinator.discovery_in_progress,
            devices=items,
        )

    async def run_discovery(self, *, probe_banners: bool = True) -> DiscoveryResponse:
        items = await self.coordinator.run_discovery(probe_banners=probe_banners)
        return DiscoveryResponse(
            total=len(items),
            unmodeled_count=sum(1 for d in items if not d.is_modeled),
            last_discovery_at=self.coordinator.last_discovery_at,
            discovery_in_progress=self.coordinator.discovery_in_progress,
            devices=items,
        )

    def incidents(
        self,
        *,
        hours: int = 168,
        limit: int = 100,
        role_id: str | None = None,
        category: str | None = None,
    ) -> list[IncidentEvent]:
        return self.coordinator.recorder.list_incidents(
            since_hours=max(1, min(2160, hours)),
            limit=max(1, min(500, limit)),
            role_id=role_id,
            category=category,
        )

    def incident_snapshot(self, incident_id: str) -> FaultSnapshot | None:
        return self.coordinator.recorder.get_fault_snapshot(incident_id)

    def export_fixture(self, incident_id: str) -> FixtureExportResponse | None:
        raw = self.coordinator.recorder.export_redacted_fixture(incident_id)
        if raw is None:
            return None
        return FixtureExportResponse.model_validate(raw)

    def telemetry_series(
        self,
        role_id: str,
        metric: str,
        *,
        hours: int = 24,
        resolution: Literal["auto", "raw", "5m"] = "auto",
    ) -> TelemetrySeriesResponse:
        bounded_hours = max(1, min(2160, hours))
        effective_res, raw_points = self.coordinator.recorder.query_telemetry_series(
            role_id,
            metric,
            hours=bounded_hours,
            resolution=resolution,
        )
        return TelemetrySeriesResponse(
            role_id=role_id,
            metric=metric,
            resolution=effective_res,
            hours=bounded_hours,
            points=[TelemetryPoint.model_validate(p) for p in raw_points],
        )

    def set_burst_mode(
        self, *, enabled: bool, duration_seconds: int | None = None
    ) -> BurstStatusResponse:
        if enabled:
            until = self.coordinator.enable_burst_mode(duration_seconds=duration_seconds)
            return BurstStatusResponse(burst_mode=True, active_until=until)
        self.coordinator.disable_burst_mode()
        return BurstStatusResponse(burst_mode=False, active_until=None)

    def toggle_burst_mode(self, *, duration_seconds: int | None = None) -> BurstStatusResponse:
        if self.coordinator.burst_mode_active:
            return self.set_burst_mode(enabled=False)
        return self.set_burst_mode(enabled=True, duration_seconds=duration_seconds)
