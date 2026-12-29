"""Tests for typed FastAPI endpoints, telemetry, device drilldown, and MCP guard."""

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from netorch.api import create_app
from netorch.config import AppSettings
from netorch.mcp_server import is_safe_mcp_bind_host
from netorch.models import TelemetrySample


def test_fastapi_endpoints_and_burst_controls(tmp_path: Path) -> None:
    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        ui_dist_dir=tmp_path / "no-ui-dist",
        read_only=True,
    )
    app = create_app(settings, start_background_loops=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        r_health = client.get("/healthz")
        assert r_health.status_code == 200
        health = r_health.json()
        assert health["status"] == "ok"
        assert "git_sha" in health
        assert "revision" in health

        r_ui = client.get("/")
        assert r_ui.status_code == 200
        assert "network-orchestrator" in r_ui.text
        assert 'id="netmap"' in r_ui.text

        r_twin = client.get("/api/v1/twin")
        assert r_twin.status_code == 200
        twin = r_twin.json()
        assert "revision" in twin
        assert "generated_at" in twin
        assert "active_issues" in twin
        first_dev = twin["devices"][0]
        assert "ups_protected" in first_dev
        assert "upstream_role_ids" in first_dev
        assert "downstream_role_ids" in first_dev
        assert "driver_name" in first_dev
        assert "credentials_configured" in first_dev

        role_id = first_dev["identity"]["role_id"]
        r_dev = client.get(f"/api/v1/devices/{role_id}")
        assert r_dev.status_code == 200
        assert r_dev.json()["device"]["identity"]["role_id"] == role_id

        r_404 = client.get("/api/v1/devices/nonexistent-role")
        assert r_404.status_code == 404

        # Buffer a telemetry point in RAM and verify /api/v1/telemetry reads it without flushing
        app.state.coordinator.recorder.buffer_telemetry(
            TelemetrySample(
                ts=datetime.now(UTC),
                role_id=role_id,
                metric="latency_ms",
                value=12.5,
            )
        )
        r_tel = client.get(f"/api/v1/telemetry?role_id={role_id}&metric=latency_ms&hours=24")
        assert r_tel.status_code == 200
        tel = r_tel.json()
        assert tel["role_id"] == role_id
        assert tel["metric"] == "latency_ms"
        assert len(tel["points"]) == 1
        assert tel["points"][0]["value"] == 12.5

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

        # Idempotent PUT burst mode
        r_put_on = client.put(
            "/api/v1/diagnostics/burst", json={"enabled": True, "duration_seconds": 120}
        )
        assert r_put_on.status_code == 200
        assert r_put_on.json()["burst_mode"] is True
        assert r_put_on.json()["active_until"] is not None

        r_put_off = client.put("/api/v1/diagnostics/burst", json={"enabled": False})
        assert r_put_off.status_code == 200
        assert r_put_off.json()["burst_mode"] is False

        # Backward-compatible POST toggle with bounded query param
        r_burst = client.post("/api/v1/diagnostics/burst?duration_seconds=60")
        assert r_burst.status_code == 200
        assert r_burst.json()["burst_mode"] is True

        r_bad_burst = client.post("/api/v1/diagnostics/burst?duration_seconds=999999")
        assert r_bad_burst.status_code == 422


def test_http_mcp_endpoint_auth_and_tools(tmp_path: Path) -> None:
    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        read_only=True,
        mcp_bearer_token="test-token-123",
    )
    app = create_app(settings, start_background_loops=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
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
        assert "get_device_detail" in tool_names
        assert "get_telemetry_series" in tool_names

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

        # Invalid JSON-RPC argument types return clean -32602 error
        r_bad = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_since_last_visit", "arguments": {"hours": "not-an-int"}},
            },
        )
        assert r_bad.status_code == 200
        assert r_bad.json()["error"]["code"] == -32602


def test_mcp_bind_host_safety_guard() -> None:
    assert is_safe_mcp_bind_host("127.0.0.1") is True
    assert is_safe_mcp_bind_host("100.88.12.34") is True  # Tailscale CGNAT
    assert is_safe_mcp_bind_host("0.0.0.0") is False
    assert is_safe_mcp_bind_host("10.10.0.10") is False


def test_spa_static_serving_and_deep_link_fallback(tmp_path: Path) -> None:
    ui_dir = tmp_path / "ui-dist"
    assets = ui_dir / "assets"
    assets.mkdir(parents=True)
    (ui_dir / "index.html").write_text("<!doctype html><div id='root'>SPA</div>", encoding="utf-8")
    (assets / "bundle.js").write_text("console.log('ok');", encoding="utf-8")

    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        ui_dist_dir=ui_dir,
        read_only=True,
    )
    app = create_app(settings, start_background_loops=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert "<div id='root'>SPA</div>" in r_root.text

        # Deep-linked React Router paths serve index.html
        r_deep = client.get("/devices/wan-gateway")
        assert r_deep.status_code == 200
        assert "<div id='root'>SPA</div>" in r_deep.text

        # Static assets serve directly
        r_asset = client.get("/assets/bundle.js")
        assert r_asset.status_code == 200
        assert "console.log('ok');" in r_asset.text

        # Unknown /api/* paths must still return 404 JSON, never index.html
        r_missing_api = client.get("/api/v1/does-not-exist")
        assert r_missing_api.status_code == 404
