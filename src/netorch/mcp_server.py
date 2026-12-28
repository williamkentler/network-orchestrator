"""Read-Only Diagnostic MCP server (strictly bound to Tailscale / loopback).

Exposes v0.1 read-only diagnostic tools so an AI assistant connected over Tailscale
can inspect live topology bottlenecks, recent incidents, and export secret-scrubbed
unit-test fixtures without any write/mutation blast radius.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from .config import AppSettings, load_site_bundle
from .engine import OrchestratorCoordinator
from .redaction import redact_data
from .storage import FlightRecorder


def is_safe_mcp_bind_host(host: str) -> bool:
    """Allow loopback or Tailscale CGNAT (100.64.0.0/10) addresses only; reject 0.0.0.0."""
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    tailscale_net = ipaddress.ip_network("100.64.0.0/10")
    return ip in tailscale_net


def build_mcp_server(settings: AppSettings) -> Any:
    """Construct a FastMCP read-only diagnostic server (requires optional ``mcp`` extra)."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            "The optional 'mcp' package is not installed. Run: pip install 'network-orchestrator[mcp]'"
        ) from exc

    if not is_safe_mcp_bind_host(settings.mcp_bind_host):
        raise ValueError(
            f"Refusing unsafe MCP bind host '{settings.mcp_bind_host}'. "
            "Bind strictly to loopback (127.0.0.1) or a Tailscale 100.64.0.0/10 IP."
        )

    bundle = load_site_bundle(settings.site_dir)
    recorder = FlightRecorder(settings.data_dir)
    coordinator = OrchestratorCoordinator(bundle, recorder, settings)

    mcp = FastMCP("network-orchestrator-readonly")

    @mcp.tool()
    async def get_since_last_visit(hours: int = 168) -> dict[str, Any]:
        """Return a plain-English 'Since Last Visit' site health & incident digest."""
        return redact_data(coordinator.since_last_visit(hours=hours).model_dump(mode="json"))

    @mcp.tool()
    async def get_topology_and_bottlenecks() -> dict[str, Any]:
        """Probe site capabilities and return hardware/topology bottlenecks with What-If upgrades."""
        await coordinator.probe_all_capabilities()
        return redact_data(
            {
                "site_name": bundle.site.name,
                "bottlenecks": [f.model_dump(mode="json") for f in coordinator.bottlenecks()],
                "capabilities": {
                    k: v.model_dump(mode="json") for k, v in recorder.capabilities.items()
                },
            }
        )

    @mcp.tool()
    async def get_recent_incidents(hours: int = 168, limit: int = 50) -> list[dict[str, Any]]:
        """List recent black-box flight-recorder incidents (outages, uptime resets, power events)."""
        return redact_data(
            [i.model_dump(mode="json") for i in recorder.list_incidents(since_hours=hours, limit=limit)]
        )

    @mcp.tool()
    async def get_raw_error_snapshot(incident_id: str) -> dict[str, Any]:
        """Fetch a secret-scrubbed raw API error snapshot captured for an incident."""
        snap = recorder.get_fault_snapshot(incident_id)
        if snap is None:
            return {"error": f"No fault snapshot found for {incident_id}"}
        return redact_data(snap.model_dump(mode="json"))

    @mcp.tool()
    async def export_redacted_fixture(incident_id: str) -> dict[str, Any]:
        """Export a secret-scrubbed unit-test fixture JSON payload from a real incident."""
        fixture = recorder.export_redacted_fixture(incident_id)
        if fixture is None:
            return {"error": f"No fault snapshot found for {incident_id}"}
        return redact_data(fixture)

    return mcp
