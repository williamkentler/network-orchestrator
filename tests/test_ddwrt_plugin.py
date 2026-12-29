"""Unit tests for the Silver-tier read-first DD-WRT SSH plugin and Burst Mode protection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from netorch.config import AppSettings
from netorch.engine import OrchestratorCoordinator
from netorch.models import (
    AssuranceLevel,
    CapabilityKey,
    DeviceIdentity,
    DeviceRole,
    DeviceSpec,
    DriverConfigSpec,
    SiteBundle,
    SiteMetadata,
    TopologySpec,
)
from netorch.plugins import PluginManager
from netorch.plugins.ddwrt import DdwrtPlugin, parse_ddwrt_snapshot, validate_ssh_target
from netorch.storage import FlightRecorder

SAMPLE_DDWRT_STDOUT = """===UPTIME===
123456.78 98765.43
===LOADAVG===
0.18 0.12 0.09 1/45 1234
===MEMINFO===
MemTotal:         126000 kB
MemFree:           63000 kB
Buffers:            6000 kB
Cached:            25500 kB
===NVRAM===
router_name=av-desk-router
boardtype=0x0646
dist_type=dd-wrt
os_version=v3.0-r54210
lan_ipaddr=10.20.0.1
wan_ipaddr=10.10.0.20
wl0_mode=ap
wl0_ssid=AV_Control_WiFi
dhcp_enable=1
wshaper_enable=0
===LEASES===
86400 11:22:33:44:55:66 10.20.0.50 ipad-mixer *
86400 aa:bb:cc:dd:ee:01 10.20.0.51 lighting-pc *
===ARP===
IP address       HW type     Flags       HW address            Mask     Device
10.20.0.50       0x1         0x2         11:22:33:44:55:66     *        br0
10.20.0.60       0x1         0x2         22:33:44:55:66:77     *        br0
10.20.0.99       0x1         0x0         00:00:00:00:00:00     *        br0
===WL===
assoclist 11:22:33:44:55:66
"""


def _make_ddwrt_device() -> DeviceSpec:
    return DeviceSpec(
        identity=DeviceIdentity(role_id="av-ddwrt", display_name="AV Desk DD-WRT"),
        role=DeviceRole.GATEWAY,
        domain="av_conventional",
        management_ip="10.20.0.1",
        operating_mode="router_with_ap",
        driver=DriverConfigSpec(name="ddwrt", options={"username": "root"}),
    )


def test_parse_ddwrt_snapshot_merges_leases_arp_and_wl() -> None:
    parsed, clients = parse_ddwrt_snapshot(
        SAMPLE_DDWRT_STDOUT,
        role_id="av-ddwrt",
        device_name="AV Desk DD-WRT",
    )
    assert parsed["uptime_seconds"] == 123456
    assert parsed["load_1m"] == 0.18
    assert parsed["cpu_pct"] == 18.0
    assert parsed["mem_pct"] == 25.0
    assert parsed["nvram"]["wl0_ssid"] == "AV_Control_WiFi"

    by_mac = {c.mac_address: c for c in clients}
    assert len(by_mac) == 3  # 00:00:00:00:00:00 incomplete ARP excluded

    ipad = by_mac["11:22:33:44:55:66"]
    assert ipad.ip_address == "10.20.0.50"
    assert ipad.name == "ipad-mixer"
    assert ipad.wireless is True
    assert ipad.ssid == "AV_Control_WiFi"
    assert ipad.ap_name == "AV Desk DD-WRT"

    arp_only = by_mac["22:33:44:55:66:77"]
    assert arp_only.ip_address == "10.20.0.60"
    assert arp_only.wireless is False


def test_validate_ssh_target_blocks_flag_injection() -> None:
    assert validate_ssh_target("10.20.0.1", "root") is True
    assert validate_ssh_target("router.local", "admin") is True
    assert validate_ssh_target("-oProxyCommand=evil", "root") is False
    assert validate_ssh_target("10.20.0.1;id", "root") is False
    assert validate_ssh_target("10.20.0.1", "-root") is False
    assert validate_ssh_target("224.0.0.1", "root") is False


@pytest.mark.asyncio
async def test_ddwrt_plugin_observe_capabilities_and_burst_mode_protection(tmp_path: Path) -> None:
    call_count = 0

    async def fake_ssh(_cfg: Any, _cmd: str) -> tuple[int, str, str]:
        nonlocal call_count
        call_count += 1
        return 0, SAMPLE_DDWRT_STDOUT, ""

    plugin = DdwrtPlugin(ssh_runner=fake_ssh)
    dev = _make_ddwrt_device()

    # 1. Capabilities honestly report read_only + no atomic rollback
    profiles = await plugin.probe_capabilities(dev, [])
    prof = profiles[0]
    assert prof.atomic_rollback is False
    assert prof.support_for(CapabilityKey.WLAN_SSID_CRUD).level == "none"
    assert prof.support_for(CapabilityKey.DHCP_SERVER).level == "read_only"
    assert prof.support_for(CapabilityKey.WLAN_MULTI_SSID).level == "read_only"
    assert prof.support_for(CapabilityKey.OBSERVABILITY_CLIENTS).level == "full"
    assert prof.support_for(CapabilityKey.OBSERVABILITY_CLIENTS).assurance == AssuranceLevel.VERIFIED

    # 2. test_connection succeeds cleanly
    conn = await plugin.test_connection(dev)
    assert conn.ok is True
    assert "av-desk-router" in conn.summary

    # 3. Coordinator respects supports_burst_mode=False so 2s Burst Mode NEVER hammers DD-WRT SSH
    call_count = 0
    bundle = SiteBundle(
        site=SiteMetadata(site_id="test-site", name="Test Site"),
        topology=TopologySpec(devices=[dev]),
    )
    recorder = FlightRecorder(tmp_path / "data")
    pm = PluginManager(autoload_entrypoints=False)
    pm.register(plugin, source="builtin")
    coord = OrchestratorCoordinator(
        bundle,
        recorder,
        AppSettings(data_dir=tmp_path / "data"),
        plugin_manager=pm,
    )
    try:
        # First poll runs normally
        await coord.poll_once()
        assert call_count == 1
        assert recorder.observations["av-ddwrt"].status == "up"
        assert len(coord.active_clients()) == 3

        # Enable Burst Mode and trigger rapid consecutive polls: DD-WRT must be throttled!
        coord.enable_burst_mode(duration_seconds=60)
        await coord.poll_once()
        await coord.poll_once()
        assert call_count == 1, "DD-WRT (supports_burst_mode=False) must NOT be polled rapidly during Burst Mode"
    finally:
        recorder.close()
