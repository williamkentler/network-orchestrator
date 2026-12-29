"""Hardened, vendor-neutral async Coordinator.

Fixes all concurrency, fault-isolation, client-merging, and SD-card write-storm issues:
- Bounded concurrent polling with per-plugin semaphores, timeouts, and error isolation.
- Respects ``PluginManifest.supports_burst_mode`` & ``min_poll_interval_seconds`` (safe for DD-WRT SSH).
- Coordinator-owned multi-source client cache with TTL expiry & field-level MAC merging
  (populates directly from ``ObservationBatch.clients`` — 100% async & RPC-portable).
- Never lets stale client records override a verified ``down`` observation.
- Merges observations cleanly when a child has both a hub and a direct sensor probe.
- Incident deduplication/cooldown (prevents SD-card fsync storms on persistent API errors).
- Single-flight lock on discovery, instant Burst Mode wake-up, decoupled heartbeat & hourly pruning.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx

from ..config import AppSettings
from ..models import (
    AssuranceLevel,
    BottleneckFinding,
    DeviceObservation,
    DeviceSpec,
    PluginIssue,
    SinceLastVisitSummary,
    SiteBundle,
    TelemetrySample,
    UplinkObservation,
)
from ..plugins import (
    CapabilityProber,
    DiscoverySource,
    ObservationBatch,
    ObservedClient,
    ObservedSsid,
    PluginManager,
    StateObserver,
)
from ..redaction import redact_text
from ..storage import FlightRecorder
from .bottleneck import BottleneckEngine
from .discovery import DiscoveredDevice, DiscoveryEngine, merge_observed_clients

logger = logging.getLogger(__name__)

CLIENT_CACHE_TTL_SECONDS = 300
INCIDENT_COOLDOWN_SECONDS = 300


class OrchestratorCoordinator:
    """Coordinates bounded concurrent plugin polling, anomaly triage, discovery, and maintenance."""

    def __init__(
        self,
        bundle: SiteBundle,
        recorder: FlightRecorder,
        settings: AppSettings,
        plugin_manager: PluginManager | None = None,
    ) -> None:
        self.bundle = bundle
        self.recorder = recorder
        self.settings = settings
        self.bottleneck_engine = BottleneckEngine(bundle)
        self.discovery_engine = DiscoveryEngine(bundle)
        self.plugins = plugin_manager if plugin_manager is not None else PluginManager()

        # Runtime state & freshness tracking
        self.revision: int = 0
        self.last_poll_at: datetime | None = None
        self.initial_poll_complete: bool = False
        self.last_discovery_at: datetime | None = None
        self.discovery_in_progress: bool = False

        # Coordinator-owned multi-source client & SSID caches: source_role_id -> (observed_at, items)
        self._client_batches: dict[str, tuple[datetime, list[ObservedClient]]] = {}
        self._ssid_batches: dict[str, tuple[datetime, list[ObservedSsid]]] = {}
        self._last_polled_by_role: dict[str, datetime] = {}
        self._incident_cooldowns: dict[tuple[str, str, str], datetime] = {}
        self._plugin_semaphores: dict[str, asyncio.Semaphore] = {}

        self._burst_until: datetime | None = None
        self._last_heartbeat_at: datetime | None = None
        self._discovery_lock = asyncio.Lock()
        self._wake_event = asyncio.Event()
        self._stop_event = asyncio.Event()

        self._bg_tasks: list[asyncio.Task[None]] = []

    @property
    def burst_mode_active(self) -> bool:
        return self._burst_until is not None and datetime.now(UTC) < self._burst_until

    @property
    def burst_until(self) -> datetime | None:
        return self._burst_until if self.burst_mode_active else None

    @property
    def current_poll_interval_seconds(self) -> int:
        return (
            self.settings.burst_poll_seconds
            if self.burst_mode_active
            else self.settings.poll_interval_seconds
        )

    def enable_burst_mode(self, duration_seconds: int | None = None) -> datetime:
        dur = max(10, min(3600, duration_seconds or self.settings.burst_duration_seconds))
        self._burst_until = datetime.now(UTC) + timedelta(seconds=dur)
        self._wake_event.set()
        return self._burst_until

    def disable_burst_mode(self) -> None:
        self._burst_until = None
        self._wake_event.set()

    def _semaphore_for(self, plugin_id: str, max_conc: int) -> asyncio.Semaphore:
        if plugin_id not in self._plugin_semaphores:
            self._plugin_semaphores[plugin_id] = asyncio.Semaphore(max(1, max_conc))
        return self._plugin_semaphores[plugin_id]

    def _should_record_incident(self, role_id: str, category: str, title: str) -> bool:
        now = datetime.now(UTC)
        key = (role_id, category, title)
        last = self._incident_cooldowns.get(key)
        if last is not None and (now - last).total_seconds() < INCIDENT_COOLDOWN_SECONDS:
            return False
        self._incident_cooldowns[key] = now
        return True

    def _grouped_targets(self) -> list[tuple[DeviceSpec, list[DeviceSpec]]]:
        """Group controller-managed children under their parent hub for single-batch polling."""
        by_id = self.bundle.device_map()
        children_map: dict[str, list[DeviceSpec]] = {}
        managed_child_ids: set[str] = set()

        for dev in self.bundle.topology.devices:
            if dev.managed_by and dev.managed_by in by_id:
                children_map.setdefault(dev.managed_by, []).append(dev)
                managed_child_ids.add(dev.identity.role_id)

        groups: list[tuple[DeviceSpec, list[DeviceSpec]]] = []
        for dev in self.bundle.topology.devices:
            if dev.identity.role_id in managed_child_ids:
                plugin_id = dev.driver.name
                if plugin_id != "passive" and not self.plugins.is_controller_hub(plugin_id):
                    groups.append((dev, []))
                continue
            groups.append((dev, children_map.get(dev.identity.role_id, [])))
        return groups

    async def probe_all_capabilities(self) -> None:
        """Probe capabilities concurrently with per-target timeout & error isolation."""

        async def _probe_one(dev: DeviceSpec, children: list[DeviceSpec]) -> None:
            plugin_id = dev.driver.name
            plugin = self.plugins.resolve(plugin_id)
            if plugin is None:
                self.recorder.upsert_issue(
                    PluginIssue(
                        issue_id=f"missing-plugin:{dev.identity.role_id}",
                        role_id=dev.identity.role_id,
                        plugin_id=plugin_id,
                        severity="critical",
                        category="missing_plugin",
                        title=f"Plugin '{plugin_id}' not installed or failed to load",
                        summary=f"Device '{dev.identity.display_name}' references unknown plugin '{plugin_id}'.",
                        remediation="Check installed plugins at /api/v1/plugins or fix driver.name in topology.yaml.",
                    )
                )
                return
            if not isinstance(plugin, CapabilityProber):
                return
            sem = self._semaphore_for(plugin_id, plugin.manifest.max_concurrency)
            try:
                async with sem:
                    profiles = await asyncio.wait_for(
                        plugin.probe_capabilities(dev, children),
                        timeout=plugin.manifest.default_timeout_seconds,
                    )
                for profile in profiles:
                    self.recorder.update_capabilities(profile)
            except Exception as exc:  # noqa: BLE001 — isolate faulty plugins
                logger.warning("Capability probe failed for %s (%s): %s", dev.identity.role_id, plugin_id, exc)
                self.recorder.upsert_issue(
                    PluginIssue(
                        issue_id=f"probe-error:{dev.identity.role_id}",
                        role_id=dev.identity.role_id,
                        plugin_id=plugin_id,
                        severity="warning",
                        category="probe_error",
                        title=f"Capability probe failed on {dev.identity.display_name}",
                        summary=redact_text(str(exc)),
                    )
                )

        await asyncio.gather(
            *(_probe_one(dev, children) for dev, children in self._grouped_targets()),
            return_exceptions=True,
        )

    async def poll_once(self) -> list[DeviceObservation]:
        """Execute a bounded concurrent observation sweep across all targets."""
        now = datetime.now(UTC)
        is_burst = self.burst_mode_active

        async def _observe_one(
            dev: DeviceSpec, children: list[DeviceSpec]
        ) -> tuple[DeviceSpec, str, ObservationBatch | None]:
            plugin_id = dev.driver.name
            plugin = self.plugins.resolve(plugin_id)
            if plugin is None:
                return (
                    dev,
                    plugin_id,
                    ObservationBatch(
                        observations=[
                            DeviceObservation(
                                role_id=dev.identity.role_id,
                                status="degraded",
                                assurance=AssuranceLevel.BEST_EFFORT,
                                error=f"Plugin '{plugin_id}' is not registered",
                            )
                        ]
                    ),
                )
            if not isinstance(plugin, StateObserver):
                return dev, plugin_id, None

            # Respect per-plugin burst-mode opt-out & minimum poll interval (protects DD-WRT SSH!)
            last_t = self._last_polled_by_role.get(dev.identity.role_id)
            if last_t is not None:
                elapsed = (now - last_t).total_seconds()
                min_gap = (
                    plugin.manifest.default_poll_interval_seconds
                    if (is_burst and not plugin.manifest.supports_burst_mode)
                    else plugin.manifest.min_poll_interval_seconds
                )
                if is_burst and elapsed < min_gap:
                    return dev, plugin_id, None

            sem = self._semaphore_for(plugin_id, plugin.manifest.max_concurrency)
            try:
                async with sem:
                    batch = await asyncio.wait_for(
                        plugin.observe(dev, children),
                        timeout=plugin.manifest.default_timeout_seconds,
                    )
                self._last_polled_by_role[dev.identity.role_id] = datetime.now(UTC)
                return dev, plugin_id, batch
            except TimeoutError:
                return (
                    dev,
                    plugin_id,
                    ObservationBatch(
                        observations=[
                            DeviceObservation(
                                role_id=dev.identity.role_id,
                                status="degraded",
                                assurance=AssuranceLevel.INFERRED,
                                error=f"Plugin '{plugin_id}' timed out after {plugin.manifest.default_timeout_seconds}s",
                            )
                        ]
                    ),
                )
            except Exception as exc:
                logger.exception("Unhandled plugin exception on %s (%s)", dev.identity.role_id, plugin_id)
                return (
                    dev,
                    plugin_id,
                    ObservationBatch(
                        observations=[
                            DeviceObservation(
                                role_id=dev.identity.role_id,
                                status="degraded",
                                assurance=AssuranceLevel.INFERRED,
                                error=redact_text(f"Unhandled plugin error: {exc}"),
                            )
                        ]
                    ),
                )

        raw_results = await asyncio.gather(
            *(_observe_one(dev, children) for dev, children in self._grouped_targets())
        )

        # Merge observations by role_id (handles managed child + secondary sensor without clobbering!)
        merged_obs: dict[str, DeviceObservation] = {}
        for dev, plugin_id, batch in raw_results:
            if batch is None:
                continue
            for profile in batch.capabilities:
                self.recorder.update_capabilities(profile)

            if batch.clients:
                self._client_batches[dev.identity.role_id] = (datetime.now(UTC), batch.clients)
            if batch.ssids:
                self._ssid_batches[dev.identity.role_id] = (datetime.now(UTC), batch.ssids)

            keep_issue_ids: set[str] = set()
            for issue in batch.issues:
                self.recorder.upsert_issue(issue)
                keep_issue_ids.add(issue.issue_id)
            self.recorder.clear_auto_issues_for(dev.identity.role_id, plugin_id, keep_issue_ids)

            if batch.raw_error_payload is not None:
                inc_title = f"Plugin error on {dev.identity.display_name} ({plugin_id})"
                self.recorder.upsert_issue(
                    PluginIssue(
                        issue_id=f"driver-error:{dev.identity.role_id}:{plugin_id}",
                        role_id=dev.identity.role_id,
                        plugin_id=plugin_id,
                        severity="warning",
                        category="driver_error",
                        title=inc_title,
                        summary=f"Unexpected response from {dev.identity.display_name} via {plugin_id}.",
                        remediation="Inspect the redacted fault snapshot or export a unit-test fixture.",
                    )
                )
                if self._should_record_incident(dev.identity.role_id, "driver_error", inc_title):
                    self.recorder.record_incident(
                        role_id=dev.identity.role_id,
                        severity="warning",
                        category="driver_error",
                        title=inc_title,
                        plain_english_summary=(
                            f"The {plugin_id} plugin received an unexpected response from "
                            f"{dev.identity.display_name}. A secret-scrubbed raw snapshot was saved."
                        ),
                        suggested_next_check="Inspect the redacted fault snapshot or export it as a unit-test fixture.",
                        raw_snapshot=batch.raw_error_payload,
                        driver_name=plugin_id,
                        endpoint=batch.error_endpoint,
                        http_status=batch.error_http_status,
                    )

            for obs in batch.observations:
                if obs.role_id not in merged_obs:
                    merged_obs[obs.role_id] = obs
                else:
                    merged_obs[obs.role_id] = self._merge_observations(merged_obs[obs.role_id], obs)

        # Enrich passive/unprobed devices by MAC from fresh multi-source clients (NEVER override verified down!)
        clients_by_mac = {c.mac_address: c for c in self.active_clients() if c.mac_address and c.active}
        if clients_by_mac:
            dev_map = self.bundle.device_map()
            for role_id, obs in list(merged_obs.items()):
                dev = dev_map.get(role_id)
                mac = dev.identity.hardware.mac_address if dev else None
                if not (mac and mac in clients_by_mac):
                    continue
                # Never let a client table entry override a verified direct 'down' observation
                if obs.status == "down" and obs.assurance == AssuranceLevel.VERIFIED:
                    continue
                c = clients_by_mac[mac]
                uplink = obs.uplink or (
                    UplinkObservation(
                        parent_name=c.switch_name or c.ap_name,
                        parent_mac=c.switch_mac,
                        parent_port=str(c.port) if c.port is not None else None,
                        vlan_id=c.vlan_id,
                    )
                    if (c.switch_name or c.ap_name)
                    else None
                )
                merged_obs[role_id] = obs.model_copy(
                    update={
                        "status": "up" if obs.status == "unknown" else obs.status,
                        "assurance": AssuranceLevel.VERIFIED
                        if obs.status in ("up", "unknown")
                        else obs.assurance,
                        "uptime_seconds": c.uptime_seconds
                        if obs.uptime_seconds is None and c.uptime_seconds is not None
                        else obs.uptime_seconds,
                        "uplink": uplink,
                        "metrics": {
                            **obs.metrics,
                            "observed_via_client_source": c.source_plugin,
                            "switch_name": c.switch_name,
                            "switch_port": c.port,
                            "vlan_id": c.vlan_id,
                        },
                    }
                )

        all_obs = list(merged_obs.values())
        down_roles = {o.role_id for o in all_obs if o.status == "down"}
        for obs in all_obs:
            prev = self.recorder.update_observation(obs)
            self._buffer_numeric_metrics(obs)
            self._detect_anomalies(prev, obs, down_roles)

        self.last_poll_at = datetime.now(UTC)
        self.initial_poll_complete = True
        self.revision += 1
        return all_obs

    @staticmethod
    def _merge_observations(a: DeviceObservation, b: DeviceObservation) -> DeviceObservation:
        """Merge a primary observation with a secondary sensor observation without losing fields."""
        # Prefer verified over inferred for primary status/assurance
        primary, secondary = (a, b) if a.assurance == AssuranceLevel.VERIFIED else (b, a)
        return primary.model_copy(
            update={
                "latency_ms": primary.latency_ms
                if primary.latency_ms is not None
                else secondary.latency_ms,
                "packet_loss_pct": primary.packet_loss_pct
                if primary.packet_loss_pct is not None
                else secondary.packet_loss_pct,
                "uptime_seconds": primary.uptime_seconds
                if primary.uptime_seconds is not None
                else secondary.uptime_seconds,
                "system": primary.system or secondary.system,
                "uplink": primary.uplink or secondary.uplink,
                "metrics": {**secondary.metrics, **primary.metrics},
            }
        )

    def active_clients(self) -> list[ObservedClient]:
        """Return field-merged, non-stale active clients across all observed sources."""
        now = datetime.now(UTC)
        fresh: list[ObservedClient] = []
        expired_keys: list[str] = []
        for src_id, (ts, batch) in self._client_batches.items():
            if (now - ts).total_seconds() > CLIENT_CACHE_TTL_SECONDS:
                expired_keys.append(src_id)
                continue
            fresh.extend(batch)
        for k in expired_keys:
            self._client_batches.pop(k, None)
        return merge_observed_clients(fresh)

    def active_ssids(self) -> list[ObservedSsid]:
        """Return non-stale wireless SSIDs observed across all active plugins."""
        now = datetime.now(UTC)
        fresh: list[ObservedSsid] = []
        expired_keys: list[str] = []
        for src_id, (ts, batch) in self._ssid_batches.items():
            if (now - ts).total_seconds() > CLIENT_CACHE_TTL_SECONDS:
                expired_keys.append(src_id)
                continue
            fresh.extend(batch)
        for k in expired_keys:
            self._ssid_batches.pop(k, None)
        return fresh

    async def run_discovery(self, *, probe_banners: bool = True) -> list[DiscoveredDevice]:
        """Single-flight LAN/controller discovery across all DiscoverySource plugins."""
        async with self._discovery_lock:
            self.discovery_in_progress = True
            try:
                sources = self.plugins.with_trait(DiscoverySource)
                results = await self.discovery_engine.discover(
                    self.active_clients(),
                    discovery_sources=sources,
                    probe_banners=probe_banners,
                )
                self.last_discovery_at = datetime.now(UTC)
                self.revision += 1
                return results
            finally:
                self.discovery_in_progress = False

    async def _push_heartbeat_once(self) -> None:
        url = self.settings.heartbeat_url
        if not url:
            return
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url)
            if resp.is_success:
                self._last_heartbeat_at = datetime.now(UTC)
            else:
                logger.warning("External heartbeat returned HTTP %s", resp.status_code)
        except httpx.HTTPError:
            logger.warning("External heartbeat push failed (possible WAN outage)")

    def _buffer_numeric_metrics(self, obs: DeviceObservation) -> None:
        cpu = obs.system.cpu_pct if obs.system else None
        mem = obs.system.memory_pct if obs.system else None
        speed = float(obs.uplink.link_speed_mbps) if (obs.uplink and obs.uplink.link_speed_mbps) else None
        pairs = [
            ("latency_ms", obs.latency_ms),
            ("packet_loss_pct", obs.packet_loss_pct),
            ("uptime_seconds", float(obs.uptime_seconds) if obs.uptime_seconds is not None else None),
            ("client_count", float(obs.client_count) if obs.client_count is not None else None),
            ("poe_watts", obs.poe_watts),
            ("ups_battery_pct", obs.ups_battery_pct),
            ("ups_load_pct", obs.ups_load_pct),
            ("ups_input_voltage", obs.ups_input_voltage),
            ("cpu_util", cpu),
            ("mem_util", mem),
            ("link_speed_mbps", speed),
        ]
        for metric_name, val in pairs:
            if val is not None:
                self.recorder.buffer_telemetry(
                    TelemetrySample(ts=obs.observed_at, role_id=obs.role_id, metric=metric_name, value=val)
                )

    def _detect_anomalies(
        self,
        prev: DeviceObservation | None,
        cur: DeviceObservation,
        down_roles: set[str],
    ) -> None:
        dev = self.bundle.device_map().get(cur.role_id)
        label = dev.identity.display_name if dev else cur.role_id

        if prev is not None and prev.status != "down" and cur.status == "down":
            root_cause = self.bottleneck_engine.graph.find_root_cause_down(cur.role_id, down_roles)
            downstream = self.bottleneck_engine.graph.downstream_of(cur.role_id)
            if root_cause != cur.role_id:
                summary = (
                    f"{label} went unreachable, likely because upstream device '{root_cause}' is also down."
                )
                next_check = f"Check power and uplink on '{root_cause}' first before troubleshooting {label}."
            else:
                summary = f"{label} went unreachable ({cur.error or 'probe timeout'})."
                if downstream:
                    summary += f" {len(downstream)} downstream device(s) depend on this node."
                next_check = f"Check mains power, UPS status, and physical uplink on {label}."

            title = f"{label} went offline"
            if self._should_record_incident(cur.role_id, "state_transition", title):
                self.recorder.record_incident(
                    role_id=cur.role_id,
                    severity="critical" if (dev and dev.critical_tags) or downstream else "warning",
                    category="segmentation" if downstream else "state_transition",
                    title=title,
                    plain_english_summary=summary,
                    suggested_next_check=next_check,
                    root_cause_role_id=root_cause,
                    affected_downstream=downstream,
                )

        if prev is not None and prev.status == "down" and cur.status == "up":
            self.recorder.record_incident(
                role_id=cur.role_id,
                severity="info",
                category="state_transition",
                title=f"{label} recovered",
                plain_english_summary=f"{label} is reachable again.",
            )

        if (
            prev is not None
            and prev.uptime_seconds is not None
            and cur.uptime_seconds is not None
            and cur.uptime_seconds + 60 < prev.uptime_seconds
        ):
            title = f"Unexpected reboot detected on {label}"
            if self._should_record_incident(cur.role_id, "uptime_reset", title):
                self.recorder.record_incident(
                    role_id=cur.role_id,
                    severity="warning",
                    category="uptime_reset",
                    title=title,
                    plain_english_summary=(
                        f"{label}'s uptime dropped from {prev.uptime_seconds}s to {cur.uptime_seconds}s, "
                        "indicating an unscheduled reboot or mains power glitch."
                    ),
                    suggested_next_check=f"Check mains circuit / UPS coverage for {label}.",
                )

        if prev is not None and prev.ups_on_battery is False and cur.ups_on_battery is True:
            title = f"{label} switched to battery power"
            if self._should_record_incident(cur.role_id, "power_event", title):
                self.recorder.record_incident(
                    role_id=cur.role_id,
                    severity="critical",
                    category="power_event",
                    title=title,
                    plain_english_summary=(
                        f"Mains power loss or voltage sag detected by {label} "
                        f"(battery: {cur.ups_battery_pct}%, load: {cur.ups_load_pct}%)."
                    ),
                    suggested_next_check="Check site mains power and monitor unprotected switches/links for segmentation.",
                )

    def bottlenecks(self) -> list[BottleneckFinding]:
        return self.bottleneck_engine.evaluate(self.recorder.capabilities)

    def since_last_visit(self, *, hours: int = 168) -> SinceLastVisitSummary:
        incidents = self.recorder.list_incidents(since_hours=hours, limit=50)
        findings = self.bottlenecks()

        devices_total = len(self.bundle.topology.devices)
        devices_up = sum(1 for o in self.recorder.observations.values() if o.status == "up")
        devices_down = sum(1 for o in self.recorder.observations.values() if o.status == "down")
        devices_unknown = max(0, devices_total - devices_up - devices_down)

        uptime_resets = sum(1 for i in incidents if i.category == "uptime_reset")
        power_events = sum(1 for i in incidents if i.category == "power_event")
        blocked_goals = sum(1 for f in findings if f.status == "blocked")
        degraded_goals = sum(1 for f in findings if f.status == "degraded")
        active_issues = len(self.recorder.active_issues)

        if devices_down > 0 or power_events > 0:
            health = "degraded"
            headline = f"{devices_down} device(s) offline; {len(incidents)} incident(s) in the last {hours}h."
        elif incidents or blocked_goals > 0 or active_issues > 0:
            health = "attention_needed"
            headline = (
                f"{len(incidents)} incident(s) in the last {hours}h "
                f"({uptime_resets} unexpected reboot(s)); {blocked_goals} site goal(s) currently hardware-blocked."
            )
        else:
            health = "healthy"
            headline = f"Quiet window: 0 incidents in the last {hours}h and all tracked goals ready."

        return SinceLastVisitSummary(
            site_name=self.bundle.site.name,
            window_hours=hours,
            overall_health=health,  # type: ignore[arg-type]
            headline=headline,
            devices_total=devices_total,
            devices_up=devices_up,
            devices_down=devices_down,
            devices_unknown=devices_unknown,
            incidents_count=len(incidents),
            uptime_resets_count=uptime_resets,
            power_events_count=power_events,
            blocked_goals_count=blocked_goals,
            degraded_goals_count=degraded_goals,
            active_issues_count=active_issues,
            recent_incidents=incidents[:10],
        )

    async def start(self) -> None:
        self._stop_event.clear()
        await self.plugins.startup_all()
        await self.probe_all_capabilities()
        self._bg_tasks = [
            asyncio.create_task(self._poll_loop(), name="netorch-poll"),
            asyncio.create_task(self._flush_loop(), name="netorch-flush"),
            asyncio.create_task(self._discovery_loop(), name="netorch-discovery"),
            asyncio.create_task(self._maintenance_loop(), name="netorch-maintenance"),
        ]
        if self.settings.heartbeat_url:
            self._bg_tasks.append(
                asyncio.create_task(self._heartbeat_loop(), name="netorch-heartbeat")
            )

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        for task in self._bg_tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._bg_tasks.clear()
        await self.plugins.shutdown_all()
        self.recorder.close()

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except Exception:
                logger.exception("Unhandled error during coordinator poll sweep")
            self._wake_event.clear()
            interval = self.current_poll_interval_seconds
            wake_task = asyncio.create_task(self._wake_event.wait())
            stop_task = asyncio.create_task(self._stop_event.wait())
            try:
                _, pending = await asyncio.wait(
                    {wake_task, stop_task}, timeout=interval, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()
            except asyncio.CancelledError:
                wake_task.cancel()
                stop_task.cancel()
                raise

    async def _flush_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.settings.telemetry_flush_seconds
                )
            except TimeoutError:
                try:
                    self.recorder.flush_telemetry()
                except Exception:
                    logger.exception("Telemetry flush failed; samples retained in RAM buffer")

    async def _discovery_loop(self) -> None:
        # Initial brief delay so first poll populates controller clients before first discovery
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
            return
        except TimeoutError:
            pass
        while not self._stop_event.is_set():
            try:
                await self.run_discovery(probe_banners=True)
            except Exception:
                logger.exception("Background discovery sweep failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=300.0)
            except TimeoutError:
                pass

    async def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            await self._push_heartbeat_once()
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.settings.heartbeat_interval_seconds
                )
            except TimeoutError:
                pass

    async def _maintenance_loop(self) -> None:
        """Hourly 5-min telemetry rollups and retention pruning (SD-card cap protection)."""
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=3600.0)
            except TimeoutError:
                try:
                    self.recorder.rollup_and_prune(
                        raw_retention_days=self.settings.raw_telemetry_retention_days,
                        rollup_retention_days=self.settings.rollup_retention_days,
                        incident_retention_days=self.settings.incident_retention_days,
                    )
                except Exception:
                    logger.exception("Scheduled rollup_and_prune failed")
