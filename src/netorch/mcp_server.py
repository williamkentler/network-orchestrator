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


def is_allowed_mcp_client(client_host: str | None) -> bool:
    """Only allow MCP requests originating from loopback or Tailscale (100.64.0.0/10)."""
    if not client_host:
        return False
    if client_host in ("127.0.0.1", "localhost", "::1", "testclient"):
        return True
    try:
        ip = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    return ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")


MCP_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "get_since_last_visit",
        "description": "Return a plain-English 'Since Last Visit' site health and incident digest.",
        "inputSchema": {
            "type": "object",
            "properties": {"hours": {"type": "integer", "default": 168}},
        },
    },
    {
        "name": "get_topology_and_bottlenecks",
        "description": "Return hardware/topology bottlenecks, live observations, and What-If upgrades.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_plugins",
        "description": "List all loaded plugins with their quality tier, transport class, and implemented traits.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_active_clients",
        "description": "List currently active wired and wireless clients observed via controller APIs.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_discovered_devices",
        "description": "List discovered LAN devices (controller clients + local ARP + OUI vendor + HTTP/SNMP banners), highlighting unmodeled/mystery devices.",
        "inputSchema": {
            "type": "object",
            "properties": {"refresh": {"type": "boolean", "default": False}},
        },
    },
    {
        "name": "get_recent_incidents",
        "description": "List recent black-box flight-recorder incidents (outages, uptime resets, power events).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hours": {"type": "integer", "default": 168},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "get_raw_error_snapshot",
        "description": "Fetch a secret-scrubbed raw API error snapshot captured for an incident.",
        "inputSchema": {
            "type": "object",
            "properties": {"incident_id": {"type": "string"}},
            "required": ["incident_id"],
        },
    },
    {
        "name": "export_redacted_fixture",
        "description": "Export a secret-scrubbed unit-test fixture JSON payload from a real incident.",
        "inputSchema": {
            "type": "object",
            "properties": {"incident_id": {"type": "string"}},
            "required": ["incident_id"],
        },
    },
]


async def dispatch_mcp_jsonrpc(
    payload: dict[str, Any],
    coordinator: OrchestratorCoordinator,
) -> dict[str, Any]:
    """Handle read-only MCP JSON-RPC 2.0 requests (initialize, tools/list, tools/call)."""
    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "network-orchestrator-readonly", "version": "0.1.0"},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOL_SPECS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        recorder = coordinator.recorder

        if tool_name == "get_since_last_visit":
            data: Any = coordinator.since_last_visit(hours=int(args.get("hours", 168))).model_dump(
                mode="json"
            )
        elif tool_name == "get_topology_and_bottlenecks":
            data = {
                "site_name": coordinator.bundle.site.name,
                "bottlenecks": [f.model_dump(mode="json") for f in coordinator.bottlenecks()],
                "observations": {
                    k: v.model_dump(mode="json") for k, v in recorder.observations.items()
                },
            }
        elif tool_name == "get_plugins":
            data = coordinator.plugins.list_manifests()
        elif tool_name == "get_active_clients":
            data = [c.model_dump(mode="json") for c in coordinator.active_clients()]
        elif tool_name == "get_discovered_devices":
            if bool(args.get("refresh", False)):
                await coordinator.run_discovery(probe_banners=True)
            items = coordinator.discovery_engine.last_results
            data = {
                "total": len(items),
                "unmodeled_count": sum(1 for d in items if not d.is_modeled),
                "devices": [d.model_dump(mode="json") for d in items],
            }
        elif tool_name == "get_recent_incidents":
            data = [
                i.model_dump(mode="json")
                for i in recorder.list_incidents(
                    since_hours=int(args.get("hours", 168)),
                    limit=int(args.get("limit", 50)),
                )
            ]
        elif tool_name == "get_raw_error_snapshot":
            snap = recorder.get_fault_snapshot(str(args.get("incident_id", "")))
            data = snap.model_dump(mode="json") if snap else {"error": "Fault snapshot not found"}
        elif tool_name == "export_redacted_fixture":
            fix = recorder.export_redacted_fixture(str(args.get("incident_id", "")))
            data = fix if fix is not None else {"error": "Fault snapshot not found"}
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }

        import json

        scrubbed = redact_data(data)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(scrubbed, indent=2)}],
                "structuredContent": scrubbed,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Unsupported MCP method: {method}"},
    }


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
