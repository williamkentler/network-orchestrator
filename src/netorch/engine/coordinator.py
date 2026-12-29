"""DataUpdateCoordinator-style async poller, anomaly detector, and Burst Mode."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx

from ..config import AppSettings
from ..drivers import DriverRegistry, NutUpsDriver, OmadaOpenApiDriver, PingProbeDriver
from ..models import (
    AssuranceLevel,
    BottleneckFinding,
    DeviceObservation,
    DeviceSpec,
    SinceLastVisitSummary,
    SiteBundle,
    TelemetrySample,
)
from ..storage import FlightRecorder
from .bottleneck import BottleneckEngine
from .discovery import DiscoveredDevice, DiscoveryEngine

logger = logging.getLogger(__name__)


class OrchestratorCoordinator:
    """Coordinates batched driver polling, anomaly triage, and flight-recorder flushing."""

    def __init__(
        self,
        bundle: SiteBundle,
        recorder: FlightRecorder,
        settings: AppSettings,
        registry: DriverRegistry | None = None,
    ) -> None:
        self.bundle = bundle
        self.recorder = recorder
        self.settings = settings
        self.bottleneck_engine = BottleneckEngine(bundle)
        self.discovery_engine = DiscoveryEngine(bundle)

        if registry is None:
            registry = DriverRegistry()
            registry.register(PingProbeDriver())
            registry.register(OmadaOpenApiDriver())
            registry.register(NutUpsDriver())
        self.registry = registry

        self._burst_until: datetime | None = None
        self._last_heartbeat_at: datetime | None = None
        self._last_discovery_at: datetime | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._flush_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    @property
    def burst_mode_active(self) -> bool:
        return self._burst_until is not None and datetime.now(UTC) < self._burst_until

    def enable_burst_mode(self, duration_seconds: int | None = None) -> datetime:
        dur = duration_seconds or self.settings.burst_duration_seconds
        self._burst_until = datetime.now(UTC) + timedelta(seconds=dur)
        return self._burst_until

    def disable_burst_mode(self) -> None:
        self._burst_until = None

    def _grouped_targets(self) -> list[tuple[DeviceSpec, list[DeviceSpec]]]:
        """Group controller-managed children under their parent controller for single-batch fetch."""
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
                # If the child also has an explicit non-passive probe driver (e.g. ping_probe),
                # poll it independently too; otherwise its controller polls it in one batch.
                if dev.driver.name not in ("passive", "omada"):
                    groups.append((dev, []))
                continue
            groups.append((dev, children_map.get(dev.identity.role_id, [])))
        return groups

    async def probe_all_capabilities(self) -> None:
        """Probe capabilities across all devices/controllers once at startup or on demand."""
        for dev, children in self._grouped_targets():
            driver = self.registry.get(dev.driver.name)
            profiles = await driver.probe_capabilities(dev, children)
            for profile in profiles:
                self.recorder.update_capabilities(profile)

    async def poll_once(self) -> list[DeviceObservation]:
        """Execute a single batched observation sweep across all drivers."""
        all_obs: list[DeviceObservation] = []
        for dev, children in self._grouped_targets():
            driver = self.registry.get(dev.driver.name)
            result = await driver.observe(dev, children)

            for profile in result.capabilities:
                self.recorder.update_capabilities(profile)

            if result.raw_error_payload is not None:
                self.recorder.record_incident(
                    role_id=dev.identity.role_id,
                    severity="warning",
                    category="driver_error",
                    title=f"Driver error on {dev.identity.display_name} ({driver.driver_name})",
                    plain_english_summary=(
                        f"The {driver.driver_name} driver received an unexpected response from "
                        f"{dev.identity.display_name}. A secret-scrubbed raw snapshot was saved."
                    ),
                    suggested_next_check="Inspect the redacted fault snapshot or export it as a unit-test fixture.",
                    raw_snapshot=result.raw_error_payload,
                    driver_name=driver.driver_name,
                    endpoint=result.error_endpoint,
                    http_status=result.error_http_status,
                )

            all_obs.extend(result.observations)

        # Enrich non-Omada devices (e.g. endpoints, gateways) seen by MAC in controller client tables.
        # Particularly helpful in Shadow Mode when direct LAN ICMP isn't routable.
        clients_by_mac = {
            str(c.get("mac")): c for c in self.active_clients() if c.get("mac") and c.get("active", True)
        }
        if clients_by_mac:
            dev_map = self.bundle.device_map()
            enriched: list[DeviceObservation] = []
            for obs in all_obs:
                dev = dev_map.get(obs.role_id)
                mac = dev.identity.hardware.mac_address if dev else None
                if mac and mac in clients_by_mac and (obs.status in ("unknown", "down") or obs.uptime_seconds is None):
                    c = clients_by_mac[mac]
                    uptime_s = c.get("uptime_seconds")
                    obs = obs.model_copy(
                        update={
                            "status": "up" if obs.status in ("unknown", "down") else obs.status,
                            "assurance": AssuranceLevel.VERIFIED,
                            "uptime_seconds": int(uptime_s) if isinstance(uptime_s, int) else obs.uptime_seconds,
                            "metrics": {
                                **obs.metrics,
                                "observed_via_controller_client": True,
                                "switch_name": c.get("switch_name"),
                                "switch_port": c.get("port"),
                                "vlan_id": c.get("vid"),
                            },
                        }
                    )
                enriched.append(obs)
            all_obs = enriched

        down_roles = {o.role_id for o in all_obs if o.status == "down"}
        for obs in all_obs:
            prev = self.recorder.update_observation(obs)
            self._buffer_numeric_metrics(obs)
            self._detect_anomalies(prev, obs, down_roles)

        await self._maybe_push_heartbeat()
        await self._maybe_run_discovery()
        return all_obs

    async def run_discovery(self, *, probe_banners: bool = True) -> list[DiscoveredDevice]:
        """Run LAN/controller discovery and refresh cached discovered devices."""
        results = await self.discovery_engine.discover(
            self.active_clients(),
            include_arp=True,
            probe_unmodeled_banners=probe_banners,
        )
        self._last_discovery_at = datetime.now(UTC)
        return results

    async def _maybe_run_discovery(self) -> None:
        """Refresh discovery on startup and every 5 minutes (low Pi overhead)."""
        now = datetime.now(UTC)
        if (
            self._last_discovery_at is not None
            and (now - self._last_discovery_at).total_seconds() < 300
        ):
            return
        try:
            await self.run_discovery(probe_banners=True)
        except Exception:
            logger.exception("Discovery refresh failed")

    async def _maybe_push_heartbeat(self) -> None:
        """Ping external dead-man's-switch URL (e.g. Healthchecks.io) if configured."""
        url = self.settings.heartbeat_url
        if not url:
            return
        now = datetime.now(UTC)
        if (
            self._last_heartbeat_at is not None
            and (now - self._last_heartbeat_at).total_seconds()
            < self.settings.heartbeat_interval_seconds
        ):
            return
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.get(url)
            self._last_heartbeat_at = now
        except httpx.HTTPError:
            logger.warning("External heartbeat push failed (possible WAN outage)")

    def active_clients(self) -> list[dict[str, object]]:
        """Return latest observed active clients from controller drivers (e.g. Omada)."""
        driver = self.registry.get("omada")
        if isinstance(driver, OmadaOpenApiDriver):
            out: list[dict[str, object]] = []
            for clients in driver.last_clients_by_controller.values():
                out.extend(clients)
            return out
        return []

    def _buffer_numeric_metrics(self, obs: DeviceObservation) -> None:
        pairs = [
            ("latency_ms", obs.latency_ms),
            ("packet_loss_pct", obs.packet_loss_pct),
            ("uptime_seconds", float(obs.uptime_seconds) if obs.uptime_seconds is not None else None),
            ("client_count", float(obs.client_count) if obs.client_count is not None else None),
            ("poe_watts", obs.poe_watts),
            ("ups_battery_pct", obs.ups_battery_pct),
            ("ups_load_pct", obs.ups_load_pct),
            ("ups_input_voltage", obs.ups_input_voltage),
            (
                "cpu_util",
                float(obs.metrics["cpu_util"])
                if isinstance(obs.metrics.get("cpu_util"), (int, float))
                else None,
            ),
            (
                "mem_util",
                float(obs.metrics["mem_util"])
                if isinstance(obs.metrics.get("mem_util"), (int, float))
                else None,
            ),
            (
                "link_speed_mbps",
                float(obs.metrics["link_speed_mbps"])
                if isinstance(obs.metrics.get("link_speed_mbps"), (int, float))
                else None,
            ),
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

        # 1. State transition UP/DEGRADED -> DOWN (with upstream root-cause attribution!)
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

            self.recorder.record_incident(
                role_id=cur.role_id,
                severity="critical" if (dev and dev.critical_tags) or downstream else "warning",
                category="segmentation" if downstream else "state_transition",
                title=f"{label} went offline",
                plain_english_summary=summary,
                suggested_next_check=next_check,
                root_cause_role_id=root_cause,
                affected_downstream=downstream,
            )

        # 2. Recovery transition DOWN -> UP
        if prev is not None and prev.status == "down" and cur.status == "up":
            self.recorder.record_incident(
                role_id=cur.role_id,
                severity="info",
                category="state_transition",
                title=f"{label} recovered",
                plain_english_summary=f"{label} is reachable again.",
            )

        # 3. Silent uptime reset detection (catches overnight power glitches / reboots!)
        if (
            prev is not None
            and prev.uptime_seconds is not None
            and cur.uptime_seconds is not None
            and cur.uptime_seconds + 60 < prev.uptime_seconds
        ):
            self.recorder.record_incident(
                role_id=cur.role_id,
                severity="warning",
                category="uptime_reset",
                title=f"Unexpected reboot detected on {label}",
                plain_english_summary=(
                    f"{label}'s uptime dropped from {prev.uptime_seconds}s to {cur.uptime_seconds}s, "
                    "indicating an unscheduled reboot or mains power glitch."
                ),
                suggested_next_check=f"Check mains circuit / UPS coverage for {label}.",
            )

        # 4. UPS mains -> battery transition
        if prev is not None and prev.ups_on_battery is False and cur.ups_on_battery is True:
            self.recorder.record_incident(
                role_id=cur.role_id,
                severity="critical",
                category="power_event",
                title=f"{label} switched to battery power",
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

        if devices_down > 0 or power_events > 0:
            health = "degraded"
            headline = f"{devices_down} device(s) offline; {len(incidents)} incident(s) in the last {hours}h."
        elif incidents or blocked_goals > 0:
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
            recent_incidents=incidents[:10],
        )

    async def start(self) -> None:
        self._stop_event.clear()
        await self.probe_all_capabilities()
        self._poll_task = asyncio.create_task(self._poll_loop(), name="netorch-poll")
        self._flush_task = asyncio.create_task(self._flush_loop(), name="netorch-flush")

    async def stop(self) -> None:
        self._stop_event.set()
        for task in (self._poll_task, self._flush_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self.recorder.close()

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except Exception:
                logger.exception("Unhandled error during coordinator poll sweep")
            interval = (
                self.settings.burst_poll_seconds
                if self.burst_mode_active
                else self.settings.poll_interval_seconds
            )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def _flush_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.settings.telemetry_flush_seconds
                )
            except TimeoutError:
                self.recorder.flush_telemetry()
