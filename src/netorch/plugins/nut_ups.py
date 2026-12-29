"""Built-in Tier-1B NUT (Network UPS Tools) TCP telemetry plugin."""

from __future__ import annotations

import asyncio
import re

from ..models import (
    AssuranceLevel,
    CapabilityProfile,
    CapabilitySupport,
    DeviceObservation,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    TransportClass,
)
from .contracts import BasePlugin, ObservationBatch, PluginManifest

_VAR_LINE_RE = re.compile(r'^VAR\s+\S+\s+(\S+)\s+"(.*)"$')


def parse_nut_vars(lines: list[str]) -> dict[str, str]:
    """Parse NUT ``LIST VAR`` response lines into a flat key-value dict."""
    result: dict[str, str] = {}
    for line in lines:
        match = _VAR_LINE_RE.match(line.strip())
        if match:
            result[match.group(1)] = match.group(2)
    return result


class NutUpsPlugin(BasePlugin):
    """Lightweight async NUT TCP client for mains-loss, battery%, load%, and voltage."""

    manifest = PluginManifest(
        plugin_id="nut_ups",
        display_name="NUT UPS Telemetry",
        version="0.1.0",
        description="Monitors UPS mains status (OL/OB), battery %, load %, and voltage over NUT TCP.",
        quality_tier=DriverQualityTier.BRONZE,
        management_scope=ManagementScope.INFRA_SENSOR,
        transport_class=TransportClass.LOCAL_POLLING,
    )

    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]:
        caps = {
            "power.ups_telemetry": CapabilitySupport(
                level="read_only",
                assurance=AssuranceLevel.VERIFIED,
                note="Monitors mains status (OL/OB), battery %, load %, and input voltage via NUT",
            ),
            **device.capability_overrides,
        }
        return [
            CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                quality_tier=self.manifest.quality_tier,
                management_scope=self.manifest.management_scope,
                transport_class=self.manifest.transport_class,
                capabilities=caps,
            )
        ]

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> ObservationBatch:
        opts = device.driver.options
        host = str(opts.get("host") or device.management_ip or "127.0.0.1")
        port = int(opts.get("port", 3493))
        ups_name = str(opts.get("ups_name") or "ups")
        timeout_s = float(opts.get("timeout_seconds", 3.0))

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=timeout_s
            )
            writer.write(f"LIST VAR {ups_name}\n".encode("ascii"))
            await writer.drain()

            lines: list[str] = []
            while True:
                raw = await asyncio.wait_for(reader.readline(), timeout=timeout_s)
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                lines.append(line)
                if line.startswith(("END LIST VAR", "ERR ")):
                    break

            writer.write(b"LOGOUT\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        except (OSError, TimeoutError) as exc:
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="down",
                        assurance=AssuranceLevel.VERIFIED,
                        error=f"NUT connection failed ({host}:{port}): {exc}",
                    )
                ]
            )

        if any(line.startswith("ERR ") for line in lines):
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="degraded",
                        assurance=AssuranceLevel.VERIFIED,
                        error=f"NUT error: {lines[0]}",
                    )
                ],
                raw_error_payload={"nut_response": lines},
                error_endpoint=f"nut://{host}:{port}/{ups_name}",
            )

        nut_vars = parse_nut_vars(lines)
        ups_status = nut_vars.get("ups.status", "")
        on_battery = "OB" in ups_status.split()

        def _float(key: str) -> float | None:
            raw_v = nut_vars.get(key)
            if raw_v is None:
                return None
            try:
                return float(raw_v)
            except ValueError:
                return None

        obs = DeviceObservation(
            role_id=device.identity.role_id,
            status="degraded" if on_battery else "up",
            assurance=AssuranceLevel.VERIFIED,
            ups_on_battery=on_battery,
            ups_battery_pct=_float("battery.charge"),
            ups_load_pct=_float("ups.load"),
            ups_input_voltage=_float("input.voltage"),
            metrics={"ups_status": ups_status, "ups_model": nut_vars.get("ups.model")},
        )
        return ObservationBatch(observations=[obs])


def create_plugin() -> NutUpsPlugin:
    return NutUpsPlugin()
