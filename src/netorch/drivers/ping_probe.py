"""Core Tier-1C generic ICMP/TCP reachability probe driver.

Works cross-platform (Linux / Raspberry Pi 3 and Windows dev laptops) with zero root
privileges required, giving immediate Inferred observability for manual switches,
ISP gateways, AV endpoints, and inter-building links.
"""

from __future__ import annotations

import asyncio
import platform
import re
import time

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
from .base import BaseDriver, DriverObservationResult

_LATENCY_RE = re.compile(r"(?:time[=<]\s*)([0-9]+(?:\.[0-9]+)?)\s*ms", re.IGNORECASE)


async def _icmp_ping(host: str, timeout_s: float = 2.0) -> tuple[bool, float | None, str | None]:
    is_windows = platform.system().lower().startswith("win")
    if is_windows:
        cmd = ["ping", "-n", "1", "-w", str(int(timeout_s * 1000)), host]
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout_s))), host]

    start = time.perf_counter()
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s + 2.0)
    except (OSError, TimeoutError) as exc:
        return False, None, str(exc)

    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
    text = (stdout or b"").decode("utf-8", errors="replace")
    if proc.returncode != 0:
        err = (stderr or b"").decode("utf-8", errors="replace").strip() or "ICMP timeout"
        return False, None, err

    match = _LATENCY_RE.search(text)
    latency = float(match.group(1)) if match else elapsed_ms
    return True, latency, None


async def _tcp_probe(host: str, port: int, timeout_s: float = 2.0) -> tuple[bool, float | None, str | None]:
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout_s)
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        writer.close()
        await writer.wait_closed()
        return True, latency_ms, None
    except (OSError, TimeoutError) as exc:
        return False, None, str(exc)


class PingProbeDriver(BaseDriver):
    """Generic ICMP / TCP probe driver for vendor-agnostic reachability & latency."""

    driver_name = "ping_probe"
    quality_tier = DriverQualityTier.BRONZE
    management_scope = ManagementScope.INFRA_SENSOR
    transport_class = TransportClass.ICMP_PROBE

    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]:
        caps = {
            "observability.reachability": CapabilitySupport(
                level="read_only",
                assurance=AssuranceLevel.INFERRED,
                note="ICMP/TCP probe reachability and latency only",
            ),
            **device.capability_overrides,
        }
        return [
            CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.driver_name,
                quality_tier=self.quality_tier,
                management_scope=self.management_scope,
                transport_class=self.transport_class,
                operating_mode=device.operating_mode,
                capabilities=caps,
            )
        ]

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> DriverObservationResult:
        host = device.driver.options.get("host") or device.management_ip
        if not host:
            return DriverObservationResult(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="unknown",
                        assurance=AssuranceLevel.INFERRED,
                        error="No management_ip or driver.options.host configured",
                    )
                ]
            )

        tcp_port = device.driver.options.get("tcp_port")
        timeout_s = float(device.driver.options.get("timeout_seconds", 2.0))

        if tcp_port:
            ok, latency_ms, err = await _tcp_probe(str(host), int(tcp_port), timeout_s=timeout_s)
        else:
            ok, latency_ms, err = await _icmp_ping(str(host), timeout_s=timeout_s)

        obs = DeviceObservation(
            role_id=device.identity.role_id,
            status="up" if ok else "down",
            assurance=AssuranceLevel.INFERRED,
            latency_ms=latency_ms,
            packet_loss_pct=0.0 if ok else 100.0,
            error=err,
            metrics={"probe_target": host, "probe_mode": f"tcp:{tcp_port}" if tcp_port else "icmp"},
        )
        return DriverObservationResult(observations=[obs])
