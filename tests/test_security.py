"""Security, secret-redaction, SSRF, access-guard, and OpenAPI schema regression tests.

Covers CRITICAL and HIGH findings from the plugin & API boundary review:
- C1: /api/v1/twin and /api/v1/devices/{role_id} NEVER expose interpolated driver secrets.
- C2: /api/v1/* and / reject non-Tailscale LAN clients when api_trust_lan=False;
      'testclient' is NEVER accepted as a valid production client IP.
- SSRF guard: LAN banner/SNMP prober strictly allows RFC 1918 private IPv4 only.
- Redaction: JSON strings, PEM keys, URL credentials, and ssh_pass are scrubbed without
  corrupting benign words like 'passthrough' or 'bypass'.
- OpenAPI: All REST endpoints emit typed component schemas for openapi-typescript.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from netorch.api import create_app
from netorch.config import AppSettings
from netorch.mcp_server import is_allowed_mcp_client
from netorch.plugins.lan_discovery import is_allowed_lan_probe_ip
from netorch.redaction import REDACTED, redact_data, redact_text


def test_twin_and_device_detail_never_leak_driver_secrets(tmp_path: Path, monkeypatch) -> None:
    """C1 regression test: interpolated OMADA_CLIENT_SECRET must NEVER leave the server."""
    canary_secret = "SUPER_SECRET_OMADA_KEY_998877"
    canary_token = "SSH_PRIV_TOKEN_445566"
    monkeypatch.setenv("OMADA_BASE_URL", "https://127.0.0.1:1")
    monkeypatch.setenv("OMADA_OMADAC_ID", "demo-ctrl-id")
    monkeypatch.setenv("OMADA_CLIENT_ID", "demo-client-id")
    monkeypatch.setenv("OMADA_CLIENT_SECRET", canary_secret)
    monkeypatch.setenv("TEST_SSH_PASS", canary_token)

    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        read_only=True,
    )
    app = create_app(settings, start_background_loops=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        r_twin = client.get("/api/v1/twin")
        assert r_twin.status_code == 200
        assert canary_secret not in r_twin.text
        assert canary_token not in r_twin.text

        omada_devs = [
            d for d in r_twin.json()["devices"] if d["driver_name"] == "omada"
        ]
        assert omada_devs, "Expected an omada device in example campus-site"
        ctrl = omada_devs[0]
        assert ctrl["credentials_configured"] is True
        assert ctrl["driver_options"]["client_secret"] == REDACTED

        r_detail = client.get(f"/api/v1/devices/{ctrl['identity']['role_id']}")
        assert r_detail.status_code == 200
        assert canary_secret not in r_detail.text
        assert r_detail.json()["device"]["driver_options"]["client_secret"] == REDACTED


def test_api_access_guard_blocks_lan_and_testclient_by_default(tmp_path: Path) -> None:
    """C2 regression test: default config restricts API/UI to loopback & Tailscale 100.64.0.0/10."""
    assert is_allowed_mcp_client("testclient") is False
    assert is_allowed_mcp_client("192.168.1.50") is False
    assert is_allowed_mcp_client("127.0.0.1") is True
    assert is_allowed_mcp_client("100.64.12.34") is True

    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        read_only=True,
        api_trust_lan=False,
    )
    app = create_app(settings, start_background_loops=False)

    # Untrusted LAN client -> 403 on API and UI, 200 on /healthz
    with TestClient(app, client=("192.168.1.50", 50000)) as lan_client:
        assert lan_client.get("/healthz").status_code == 200
        assert lan_client.get("/api/v1/twin").status_code == 403
        assert lan_client.get("/").status_code == 403
        assert lan_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 403

    # Default Starlette 'testclient' host string -> rejected in production mode!
    with TestClient(app, client=("testclient", 50000)) as tc_client:
        assert tc_client.get("/api/v1/twin").status_code == 403

    # Tailscale CGNAT client -> 200 on API and UI
    with TestClient(app, client=("100.64.12.34", 50000)) as ts_client:
        assert ts_client.get("/api/v1/twin").status_code == 200
        assert ts_client.get("/").status_code == 200

    # Explicit opt-in api_trust_lan=True allows LAN on /api/v1/* but NEVER on /mcp
    lan_settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data2",
        read_only=True,
        api_trust_lan=True,
    )
    lan_app = create_app(lan_settings, start_background_loops=False)
    with TestClient(lan_app, client=("192.168.1.50", 50000)) as lan_ok:
        assert lan_ok.get("/api/v1/twin").status_code == 200
        assert lan_ok.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 403


def test_ssrf_lan_probe_ip_guard() -> None:
    """LAN banner/SNMP prober must only touch RFC 1918 private IPv4 addresses."""
    assert is_allowed_lan_probe_ip("10.10.0.5") is True
    assert is_allowed_lan_probe_ip("172.16.4.20") is True
    assert is_allowed_lan_probe_ip("192.168.50.34") is True

    # Blocked targets: loopback, cloud metadata link-local, public IPs, Tailscale CGNAT, multicast, IPv6
    for blocked in (
        "127.0.0.1",
        "169.254.169.254",
        "8.8.8.8",
        "100.64.12.34",
        "224.0.0.1",
        "0.0.0.0",
        "::1",
        "not-an-ip",
    ):
        assert is_allowed_lan_probe_ip(blocked) is False, f"Should block {blocked}"


def test_hardened_redaction_patterns() -> None:
    raw = (
        '{"client_secret": "sec-with spaces", "accessToken": "tok123"} '
        "url=https://admin:hunter2@10.0.0.1/api "
        "ssh_pass=my_pw passthrough=true bypass=1 "
        "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAAB3NzaC1yc2EAAA\n-----END OPENSSH PRIVATE KEY-----"
    )
    cleaned = redact_text(raw)
    assert "sec-with spaces" not in cleaned
    assert "tok123" not in cleaned
    assert "hunter2" not in cleaned
    assert "my_pw" not in cleaned
    assert "AAAAB3NzaC1yc2EAAA" not in cleaned
    assert REDACTED in cleaned
    assert "passthrough=true" in cleaned
    assert "bypass=1" in cleaned

    nested = redact_data(
        {"ssh_pass": "secret1", "client_secret": "secret2", "passthrough": True, "host": "10.0.0.1"}
    )
    assert nested["ssh_pass"] == REDACTED
    assert nested["client_secret"] == REDACTED
    assert nested["passthrough"] is True
    assert nested["host"] == "10.0.0.1"


def test_openapi_emits_typed_schemas_for_ui_codegen(tmp_path: Path) -> None:
    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        read_only=True,
    )
    app = create_app(settings, start_background_loops=False)
    schema = app.openapi()
    components = schema["components"]["schemas"]
    for expected in (
        "HealthResponse",
        "TwinSnapshotResponse",
        "TwinDeviceView",
        "DeviceDetailResponse",
        "DiscoveryResponse",
        "TelemetrySeriesResponse",
        "PluginDescriptor",
        "BurstStatusResponse",
    ):
        assert expected in components, f"Missing OpenAPI schema component: {expected}"
