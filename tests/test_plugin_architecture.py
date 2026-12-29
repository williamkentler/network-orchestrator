"""Architecture enforcement tests for the Composable Plugin system.

Guarantees Core (engine/ and api/) stays 100% vendor-neutral forever:
- No concrete vendor plugin imports anywhere in engine/ or api/
- Entry-point auto-discovery loads all built-in plugins
- Custom/third-party plugins implementing ClientSource or DiscoverySource plug in cleanly
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from netorch.config import load_site_bundle
from netorch.engine.discovery import DiscoveryEngine
from netorch.models import DriverQualityTier, ManagementScope, TransportClass
from netorch.plugins import (
    BasePlugin,
    ClientSource,
    DiscoveryFact,
    DiscoverySource,
    ObservedClient,
    PluginManager,
    PluginManifest,
)

FORBIDDEN_VENDOR_MODULES = {
    "omada",
    "openwrt",
    "ddwrt",
    "nut_ups",
    "ping_probe",
    "lan_discovery",
}


def test_core_has_no_concrete_vendor_plugin_imports() -> None:
    """AST guard: engine/ and api/ must never import vendor-specific plugin modules."""
    repo_src = Path(__file__).resolve().parents[1] / "src" / "netorch"
    checked_dirs = [repo_src / "engine", repo_src / "api"]

    violations: list[str] = []
    for folder in checked_dirs:
        for py_file in folder.rglob("*.py"):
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


def test_plugin_manager_discovers_builtin_entrypoints() -> None:
    pm = PluginManager(autoload_entrypoints=True)
    manifests = {m["plugin_id"]: m for m in pm.list_manifests()}

    for expected in ("passive", "ping_probe", "omada", "nut_ups", "lan_discovery"):
        assert expected in manifests, f"Missing built-in entry point: {expected}"

    assert pm.is_controller_hub("omada") is True
    assert pm.is_controller_hub("ping_probe") is False
    assert "ClientSource" in manifests["omada"]["traits"]
    assert "DiscoverySource" in manifests["lan_discovery"]["traits"]


class _MockThirdPartyDiscoveryPlugin(BasePlugin):
    manifest = PluginManifest(
        plugin_id="mock_openwrt_lldp",
        display_name="Mock OpenWrt LLDP Discovery",
        quality_tier=DriverQualityTier.SILVER,
        management_scope=ManagementScope.STANDALONE_DEVICE,
        transport_class=TransportClass.LOCAL_RPC,
    )

    def cached_clients(self) -> list[ObservedClient]:
        return [
            ObservedClient(
                mac_address="11:22:33:44:55:66",
                ip_address="10.10.0.99",
                name="openwrt-client",
                source_plugin=self.manifest.plugin_id,
            )
        ]

    async def collect_facts(
        self,
        *,
        known_ips_to_probe: list[tuple[str, str]] | None = None,
        probe_banners: bool = True,
    ) -> list[DiscoveryFact]:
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
    mock = _MockThirdPartyDiscoveryPlugin()
    pm.register(mock, source="external")

    assert len(pm.with_trait(ClientSource)) == 1
    assert len(pm.with_trait(DiscoverySource)) == 1

    bundle = load_site_bundle(Path("./examples/campus-site"))
    engine = DiscoveryEngine(bundle)
    clients = [c for p in pm.with_trait(ClientSource) for c in p.cached_clients()]
    results = await engine.discover(clients, discovery_sources=pm.with_trait(DiscoverySource))

    assert len(results) == 1
    assert results[0].hostname == "openwrt-client"
    assert results[0].http_title == "OpenWrt LuCI"
    assert "clients:mock_openwrt_lldp" in results[0].sources
    assert "mock_lldp" in results[0].sources
