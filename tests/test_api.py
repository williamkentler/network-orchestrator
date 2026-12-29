"""Tests for FastAPI endpoints and MCP bind-host safety guard."""

from pathlib import Path

from fastapi.testclient import TestClient

from netorch.api import create_app
from netorch.config import AppSettings
from netorch.mcp_server import is_safe_mcp_bind_host


def test_fastapi_endpoints_and_burst_toggle(tmp_path: Path) -> None:
    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        read_only=True,
    )
    app = create_app(settings, start_background_loops=False)
    with TestClient(app) as client:
        r_health = client.get("/healthz")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"
        assert "git_sha" in r_health.json()

        r_ui = client.get("/")
        assert r_ui.status_code == 200
        assert "network-orchestrator" in r_ui.text
        assert 'id="netmap"' in r_ui.text

        r_disc = client.get("/api/v1/discovery")
        assert r_disc.status_code == 200
        assert "unmodeled_count" in r_disc.json()

        r_plugins = client.get("/api/v1/plugins")
        assert r_plugins.status_code == 200
        plugin_ids = {p["plugin_id"] for p in r_plugins.json()}
        assert {"passive", "ping_probe", "omada", "nut_ups", "lan_discovery"} <= plugin_ids

        r_bn = client.get("/api/v1/bottlenecks")
        assert r_bn.status_code == 200
        findings = r_bn.json()
        assert len(findings) >= 5
        assert any(f["status"] == "blocked" for f in findings)

        r_sum = client.get("/api/v1/summary?hours=168")
        assert r_sum.status_code == 200
        assert r_sum.json()["site_name"] == "Example Hybrid Campus"

        r_burst = client.post("/api/v1/diagnostics/burst")
        assert r_burst.status_code == 200
        assert r_burst.json()["burst_mode"] is True


def test_http_mcp_endpoint_auth_and_tools(tmp_path: Path) -> None:
    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        read_only=True,
        mcp_bearer_token="test-token-123",
    )
    app = create_app(settings, start_background_loops=False)
    with TestClient(app) as client:
        # Missing bearer token -> 401
        r_unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r_unauth.status_code == 401

        headers = {"Authorization": "Bearer test-token-123"}
        r_list = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_list.status_code == 200
        tool_names = {t["name"] for t in r_list.json()["result"]["tools"]}
        assert "get_since_last_visit" in tool_names
        assert "get_topology_and_bottlenecks" in tool_names

        r_call = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_since_last_visit", "arguments": {"hours": 24}},
            },
        )
        assert r_call.status_code == 200
        assert r_call.json()["result"]["structuredContent"]["site_name"] == "Example Hybrid Campus"


def test_mcp_bind_host_safety_guard() -> None:
    assert is_safe_mcp_bind_host("127.0.0.1") is True
    assert is_safe_mcp_bind_host("100.88.12.34") is True  # Tailscale CGNAT
    assert is_safe_mcp_bind_host("0.0.0.0") is False
    assert is_safe_mcp_bind_host("10.10.0.10") is False
