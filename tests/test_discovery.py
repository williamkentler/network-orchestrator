"""Tests for the LAN Discovery Engine, OUI lookup, and ARP parsing."""

from pathlib import Path

import pytest

from netorch.config import load_site_bundle
from netorch.engine.discovery import DiscoveryEngine, lookup_oui
from netorch.plugins.lan_discovery import parse_arp_output


def test_oui_lookup_known_and_randomized_macs() -> None:
    vendor, cat = lookup_oui("3C-37-86-AA-BB-CC")
    assert vendor == "Netgear"
    assert cat == "network"

    vendor_cam, cat_cam = lookup_oui("54:C4:15:11:22:33")
    assert vendor_cam == "Hikvision"
    assert cat_cam == "camera_iot"

    # Locally administered bit set (second hex char 'E') -> randomized client MAC
    vendor_rand, cat_rand = lookup_oui("8E:36:7D:11:22:33")
    assert "Randomized" in vendor_rand
    assert cat_rand == "client_random_mac"


def test_parse_linux_and_windows_arp_output() -> None:
    linux_sample = (
        "10.10.0.1 dev eth0 lladdr bc:30:d9:11:22:33 REACHABLE\n"
        "10.10.0.55 dev eth0 lladdr dc:a6:32:44:55:66 STALE\n"
    )
    parsed_lin = parse_arp_output(linux_sample)
    assert len(parsed_lin) == 2
    assert parsed_lin[0]["ip"] == "10.10.0.1"
    assert parsed_lin[0]["mac"] == "BC:30:D9:11:22:33"

    win_sample = "  10.10.0.21            aa-bb-cc-00-00-11     dynamic\n"
    parsed_win = parse_arp_output(win_sample)
    assert len(parsed_win) == 1
    assert parsed_win[0]["mac"] == "AA:BB:CC:00:00:11"


@pytest.mark.asyncio
async def test_discovery_separates_modeled_and_unmodeled_clients() -> None:
    bundle = load_site_bundle(Path("./examples/campus-site"))
    engine = DiscoveryEngine(bundle)
    clients = [
        {
            "mac": "AA:BB:CC:00:00:11",
            "ip": "10.10.0.21",
            "name": "Core Switch",
            "switch_name": "Core",
            "port": 1,
        },
        {
            "mac": "54:C4:15:AA:BB:CC",
            "ip": None,
            "name": "Mystery Cam",
            "switch_name": "Building B Switch",
            "port": 15,
            "uptime_seconds": 9000,
        },
    ]

    results = await engine.discover(clients, discovery_sources=[], probe_banners=False)
    assert len(results) == 2

    unmodeled = [r for r in results if not r.is_modeled]
    assert len(unmodeled) == 1
    assert unmodeled[0].vendor == "Hikvision"
    assert unmodeled[0].switch_port == 15

    modeled = [r for r in results if r.is_modeled]
    assert modeled[0].modeled_role_id == "sw-building-a"
