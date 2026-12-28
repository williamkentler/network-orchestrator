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

        r_ui = client.get("/")
        assert r_ui.status_code == 200
        assert "network-orchestrator" in r_ui.text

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


def test_mcp_bind_host_safety_guard() -> None:
    assert is_safe_mcp_bind_host("127.0.0.1") is True
    assert is_safe_mcp_bind_host("100.88.12.34") is True  # Tailscale CGNAT
    assert is_safe_mcp_bind_host("0.0.0.0") is False
    assert is_safe_mcp_bind_host("10.10.0.10") is False
