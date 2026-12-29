"""Read-Only Diagnostic MCP server (strictly bound to Tailscale / loopback).

Delegates all operations to ``OrchestratorService`` so HTTP ``/mcp`` and stdio
``FastMCP`` expose one identical, secret-scrubbed, bounded read-only contract.
"""

from __future__ import annotations

import ipaddress
import json
from typing import Any

from .config import AppSettings, load_site_bundle
from .engine import OrchestratorCoordinator
from .redaction import redact_data
from .service import OrchestratorService
from .storage import FlightRecorder

_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def is_safe_mcp_bind_host(host: str) -> bool:
    """Allow loopback or Tailscale CGNAT (100.64.0.0/10) addresses only; reject 0.0.0.0."""
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip in _TAILSCALE_NET


def is_allowed_tailnet_or_loopback(client_host: str | None) -> bool:
    """Allow requests originating strictly from loopback or Tailscale (100.64.0.0/10)."""
    if not client_host:
        return False
    if client_host in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    return ip.is_loopback or ip in _TAILSCALE_NET


# Backward-compatible alias used by existing callers and tests
is_allowed_mcp_client = is_allowed_tailnet_or_loopback


def _bounded_int(val: Any, default: int, lo: int, hi: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool):
        raise TypeError("boolean is not a valid integer parameter")
    num = int(val)
    return max(lo, min(hi, num))


MCP_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "get_since_last_visit",
        "description": "Return a plain-English 'Since Last Visit' site health and incident digest.",
        "inputSchema": {
            "type": "object",
            "properties": {"hours": {"type": "integer", "default": 168, "minimum": 1, "maximum": 2160}},
        },
    },
    {
        "name": "get_topology_and_bottlenecks",
        "description": "Return hardware/topology bottlenecks, live observations, active issues, and What-If upgrades.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_layer3_topology",
        "description": "Return the logical Layer 3 diagram model (VLANs, IPv4 subnets, gateways, internet posture, routes, and multi-homed devices).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_device_detail",
        "description": "Return secret-safe spec, live observation, capabilities, issues, and available metrics for one device role_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role_id": {"type": "string"},
                "hours": {"type": "integer", "default": 168, "minimum": 1, "maximum": 2160},
            },
            "required": ["role_id"],
        },
    },
    {
        "name": "get_telemetry_series",
        "description": "Return time-ordered numeric telemetry series (latency_ms, cpu_util, etc.) for a device.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role_id": {"type": "string"},
                "metric": {"type": "string"},
                "hours": {"type": "integer", "default": 24, "minimum": 1, "maximum": 2160},
                "resolution": {"type": "string", "enum": ["auto", "raw", "5m"], "default": "auto"},
            },
            "required": ["role_id", "metric"],
        },
    },
    {
        "name": "get_plugins",
        "description": "List all loaded plugins with their quality tier, transport class, scheduling limits, and implemented traits.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_active_clients",
        "description": "List currently active wired and wireless clients merged across all observed plugins.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_discovered_devices",
        "description": "List discovered LAN devices (controller clients + local ARP + OUI vendor + HTTP/SNMP banners), highlighting unmodeled devices.",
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
                "hours": {"type": "integer", "default": 168, "minimum": 1, "maximum": 2160},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 500},
                "role_id": {"type": "string"},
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
    payload: Any,
    service_or_coordinator: OrchestratorService | OrchestratorCoordinator,
) -> dict[str, Any]:
    """Handle read-only MCP JSON-RPC 2.0 requests (initialize, tools/list, tools/call)."""
    if not isinstance(payload, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: JSON object expected"},
        }

    service = (
        service_or_coordinator
        if isinstance(service_or_coordinator, OrchestratorService)
        else OrchestratorService(service_or_coordinator)
    )

    req_id = payload.get("id")
    method = payload.get("method")
    if not isinstance(method, str) or not method:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid Request: missing method"},
        }

    params = payload.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": "Invalid params: object expected"},
        }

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
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: tool name required"},
            }
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: arguments must be an object"},
            }

        try:
            data = await _execute_mcp_tool(tool_name, args, service)
        except KeyError:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }
        except (ValueError, TypeError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Invalid tool arguments: {exc}"},
            }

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


async def _execute_mcp_tool(
    tool_name: str, args: dict[str, Any], service: OrchestratorService
) -> Any:
    if tool_name == "get_since_last_visit":
        hours = _bounded_int(args.get("hours"), 168, 1, 2160)
        return service.summary(hours=hours).model_dump(mode="json")

    if tool_name == "get_topology_and_bottlenecks":
        snap = service.twin_snapshot()
        return {
            "site_name": snap.site.name,
            "revision": snap.revision,
            "last_poll_at": snap.last_poll_at.isoformat() if snap.last_poll_at else None,
            "bottlenecks": [f.model_dump(mode="json") for f in service.bottlenecks()],
            "observations": {k: v.model_dump(mode="json") for k, v in snap.observations.items()},
            "active_issues": [i.model_dump(mode="json") for i in snap.active_issues],
        }

    if tool_name == "get_layer3_topology":
        return service.layer3_topology().model_dump(mode="json")

    if tool_name == "get_device_detail":
        role_id = str(args.get("role_id", "")).strip()
        if not role_id:
            raise ValueError("role_id is required")
        hours = _bounded_int(args.get("hours"), 168, 1, 2160)
        detail = service.device_detail(role_id, incident_hours=hours)
        return detail.model_dump(mode="json") if detail else {"error": f"Unknown role_id: {role_id}"}

    if tool_name == "get_telemetry_series":
        role_id = str(args.get("role_id", "")).strip()
        metric = str(args.get("metric", "")).strip()
        if not role_id or not metric:
            raise ValueError("role_id and metric are required")
        hours = _bounded_int(args.get("hours"), 24, 1, 2160)
        res = str(args.get("resolution", "auto"))
        if res not in ("auto", "raw", "5m"):
            raise ValueError("resolution must be 'auto', 'raw', or '5m'")
        return service.telemetry_series(
            role_id, metric, hours=hours, resolution=res  # type: ignore[arg-type]
        ).model_dump(mode="json")

    if tool_name == "get_plugins":
        return [p.model_dump(mode="json") for p in service.plugins()]

    if tool_name == "get_active_clients":
        return [c.model_dump(mode="json") for c in service.clients()]

    if tool_name == "get_discovered_devices":
        if bool(args.get("refresh", False)):
            return (await service.run_discovery(probe_banners=True)).model_dump(mode="json")
        return service.discovery().model_dump(mode="json")

    if tool_name == "get_recent_incidents":
        hours = _bounded_int(args.get("hours"), 168, 1, 2160)
        limit = _bounded_int(args.get("limit"), 50, 1, 500)
        role_id = str(args["role_id"]).strip() if args.get("role_id") else None
        return [
            i.model_dump(mode="json")
            for i in service.incidents(hours=hours, limit=limit, role_id=role_id)
        ]

    if tool_name == "get_raw_error_snapshot":
        inc_id = str(args.get("incident_id", "")).strip()
        snap = service.incident_snapshot(inc_id)
        return snap.model_dump(mode="json") if snap else {"error": "Fault snapshot not found"}

    if tool_name == "export_redacted_fixture":
        inc_id = str(args.get("incident_id", "")).strip()
        fix = service.export_fixture(inc_id)
        return fix.model_dump(mode="json") if fix else {"error": "Fault snapshot not found"}

    raise KeyError(tool_name)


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
    service = OrchestratorService(coordinator)

    mcp = FastMCP("network-orchestrator-readonly")

    @mcp.tool()
    async def get_since_last_visit(hours: int = 168) -> dict[str, Any]:
        """Return a plain-English 'Since Last Visit' site health & incident digest."""
        return redact_data(await _execute_mcp_tool("get_since_last_visit", {"hours": hours}, service))

    @mcp.tool()
    async def get_topology_and_bottlenecks() -> dict[str, Any]:
        """Probe site capabilities and return hardware/topology bottlenecks with What-If upgrades."""
        await coordinator.probe_all_capabilities()
        return redact_data(await _execute_mcp_tool("get_topology_and_bottlenecks", {}, service))

    @mcp.tool()
    async def get_layer3_topology() -> dict[str, Any]:
        """Return logical Layer 3 subnets, VLANs, gateways, routing posture, and multi-homed nodes."""
        return redact_data(await _execute_mcp_tool("get_layer3_topology", {}, service))

    @mcp.tool()
    async def get_device_detail(role_id: str, hours: int = 168) -> dict[str, Any]:
        """Return secret-safe detail, observation, and metrics for a single device."""
        return redact_data(
            await _execute_mcp_tool("get_device_detail", {"role_id": role_id, "hours": hours}, service)
        )

    @mcp.tool()
    async def get_telemetry_series(
        role_id: str, metric: str, hours: int = 24, resolution: str = "auto"
    ) -> dict[str, Any]:
        """Return time-ordered numeric telemetry samples for a device metric."""
        return redact_data(
            await _execute_mcp_tool(
                "get_telemetry_series",
                {"role_id": role_id, "metric": metric, "hours": hours, "resolution": resolution},
                service,
            )
        )

    @mcp.tool()
    async def get_plugins() -> list[dict[str, Any]]:
        """List all loaded plugins and their capabilities/traits."""
        return redact_data(await _execute_mcp_tool("get_plugins", {}, service))

    @mcp.tool()
    async def get_active_clients() -> list[dict[str, Any]]:
        """List active wired/wireless clients across all observed sources."""
        return redact_data(await _execute_mcp_tool("get_active_clients", {}, service))

    @mcp.tool()
    async def get_discovered_devices(refresh: bool = False) -> dict[str, Any]:
        """List discovered LAN devices, highlighting unmodeled devices."""
        return redact_data(
            await _execute_mcp_tool("get_discovered_devices", {"refresh": refresh}, service)
        )

    @mcp.tool()
    async def get_recent_incidents(hours: int = 168, limit: int = 50) -> list[dict[str, Any]]:
        """List recent black-box flight-recorder incidents (outages, uptime resets, power events)."""
        return redact_data(
            await _execute_mcp_tool("get_recent_incidents", {"hours": hours, "limit": limit}, service)
        )

    @mcp.tool()
    async def get_raw_error_snapshot(incident_id: str) -> dict[str, Any]:
        """Fetch a secret-scrubbed raw API error snapshot captured for an incident."""
        return redact_data(
            await _execute_mcp_tool("get_raw_error_snapshot", {"incident_id": incident_id}, service)
        )

    @mcp.tool()
    async def export_redacted_fixture(incident_id: str) -> dict[str, Any]:
        """Export a secret-scrubbed unit-test fixture JSON payload from a real incident."""
        return redact_data(
            await _execute_mcp_tool("export_redacted_fixture", {"incident_id": incident_id}, service)
        )

    return mcp
