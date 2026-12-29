"""Architecture enforcement tests for the Composable Plugin system.

Guarantees Core stays 100% vendor-neutral forever:
- No concrete vendor plugin imports anywhere in engine/, api/, models/, storage/, service.py, mcp_server.py
- Entry-point auto-discovery loads all built-in plugins
- PluginManager rejects API version mismatches and does NOT silently swallow unknown plugins
- Third-party plugins integrate cleanly using ObservationBatch.clients & DiscoveryContext
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from netorch.config import load_site_bundle
from netorch.engine.discovery import DiscoveryEngine, merge_observed_clients
from netorch.models import DeviceSpec, DriverQualityTier, ManagementScope, TransportClass
from netorch.plugins import (
    BasePlugin,
    DiscoveryContext,
    DiscoveryFact,
    DiscoverySource,
    ObservationBatch,
    ObservedClient,
    PluginManager,
    PluginManifest,
    StateObserver,
)

FORBIDDEN_VENDOR_MODULES = {
    "omada",
    "tplink_jetstream",
    "openwrt",
    "ddwrt",
    "nut_ups",
    "ping_probe",
    "lan_discovery",
}


def test_core_has_no_concrete_vendor_plugin_imports() -> None:
    """AST guard: core modules must never import vendor-specific plugin modules."""
    repo_src = Path(__file__).resolve().parents[1] / "src" / "netorch"
    checked_paths: list[Path] = []
    for folder_name in ("engine", "api", "models", "storage"):
        checked_paths.extend((repo_src / folder_name).rglob("*.py"))
    for single_file in ("service.py", "mcp_server.py", "config.py", "redaction.py"):
        p = repo_src / single_file
        if p.exists():
            checked_paths.append(p)

    violations: list[str] = []
    for py_file in checked_paths:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                parts = set(node.module.split("."))
                if parts & FORBIDDEN_VENDOR_MODULES:
                    violations.append(f"{py_file.name}: from {node.module} import ...")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    parts = set(alias.name.split("."))
                    if parts & FORBIDDEN_VENDOR_MODULES:
                        violations.append(f"{py_file.name}: import {alias.name}")

    assert not violations, f"Core vendor-coupling violations found: {violations}"


def test_plugin_manager_discovers_builtin_entrypoints_and_fails_loud() -> None:
    pm = PluginManager(autoload_entrypoints=True)
    descriptors = {d.plugin_id: d for d in pm.list_descriptors()}

    for expected in (
        "passive",
        "ping_probe",
        "omada",
        "tplink_jetstream",
        "openwrt",
        "ddwrt",
        "nut_ups",
        "lan_discovery",
    ):
        assert expected in descriptors, f"Missing built-in entry point: {expected}"

    assert pm.is_controller_hub("omada") is True
    assert pm.is_controller_hub("ping_probe") is False
    assert pm.is_controller_hub("openwrt") is False
    assert pm.is_controller_hub("ddwrt") is False
    assert "StateObserver" in descriptors["omada"].traits
    assert "IntentPlanner" in descriptors["openwrt"].traits
    assert descriptors["openwrt"].supports_atomic_rollback is True
    assert descriptors["ddwrt"].supports_burst_mode is False
    assert descriptors["ddwrt"].max_concurrency == 1
    assert "DiscoverySource" in descriptors["lan_discovery"].traits

    # Fail loud: unknown plugin must NOT silently fall back to passive
    assert pm.resolve("nonexistent_vendor") is None
    with pytest.raises(KeyError):
        pm.get("nonexistent_vendor")


def test_plugin_manager_rejects_incompatible_api_version() -> None:
    class _FuturePlugin(BasePlugin):
        manifest = PluginManifest(
            plugin_id="future_plugin",
            display_name="Future API v99",
            api_version=99,
        )

    pm = PluginManager(autoload_entrypoints=False)
    with pytest.raises(ValueError, match="api_version"):
        pm.register(_FuturePlugin(), source="external")


class _MockThirdPartyPlugin(BasePlugin):
    manifest = PluginManifest(
        plugin_id="mock_openwrt_lldp",
        display_name="Mock OpenWrt LLDP Discovery",
        quality_tier=DriverQualityTier.SILVER,
        management_scope=ManagementScope.STANDALONE_DEVICE,
        transport_class=TransportClass.LOCAL_RPC,
    )

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec]
    ) -> ObservationBatch:
        return ObservationBatch(
            clients=[
                ObservedClient(
                    mac_address="11:22:33:44:55:66",
                    ip_address="10.10.0.99",
                    name="openwrt-client",
                    source_plugin=self.manifest.plugin_id,
                )
            ]
        )

    async def collect_facts(self, context: DiscoveryContext) -> list[DiscoveryFact]:
        return [
            DiscoveryFact(
                mac_address="11:22:33:44:55:66",
                ip_address="10.10.0.99",
                source_name="mock_lldp",
                http_title="OpenWrt LuCI",
            )
        ]


@pytest.mark.asyncio
async def test_third_party_plugin_integrates_without_core_changes() -> None:
    pm = PluginManager(autoload_entrypoints=False)
    mock = _MockThirdPartyPlugin()
    pm.register(mock, source="external")

    assert len(pm.with_trait(StateObserver)) == 1
    assert len(pm.with_trait(DiscoverySource)) == 1

    bundle = load_site_bundle(Path("./examples/campus-site"))
    batch = await mock.observe(bundle.topology.devices[0], [])
    engine = DiscoveryEngine(bundle)
    results = await engine.discover(batch.clients, discovery_sources=pm.with_trait(DiscoverySource))

    assert len(results) == 1
    assert results[0].hostname == "openwrt-client"
    assert results[0].http_title == "OpenWrt LuCI"
    assert "clients:mock_openwrt_lldp" in results[0].sources
    assert "mock_lldp" in results[0].sources


def test_multi_source_client_field_merge_preserves_dhcp_and_wifi_fields() -> None:
    router_dhcp = ObservedClient(
        mac_address="AA-BB-CC-11-22-33",
        ip_address="10.10.0.42",
        name="tablet-1",
        wireless=False,
        source_plugin="openwrt",
    )
    ap_wifi = ObservedClient(
        mac_address="aa:bb:cc:11:22:33",
        ip_address=None,
        wireless=True,
        ssid="Campus_Staff",
        ap_name="Lounge AP",
        signal_level=-58,
        source_plugin="omada",
    )
    merged = merge_observed_clients([router_dhcp, ap_wifi])
    assert len(merged) == 1
    c = merged[0]
    assert c.mac_address == "AA:BB:CC:11:22:33"
    assert c.ip_address == "10.10.0.42"
    assert c.name == "tablet-1"
    assert c.wireless is True
    assert c.ssid == "Campus_Staff"
    assert c.ap_name == "Lounge AP"
    assert c.signal_level == -58
