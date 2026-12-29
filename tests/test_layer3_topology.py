"""Unit tests for the Layer 3 (Subnets, VLANs & Routing) topology synthesizer and endpoint."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from netorch.api import create_app
from netorch.config import AppSettings
from netorch.engine.layer3 import build_layer3_topology
from netorch.models import (
    DeviceIdentity,
    DeviceObservation,
    DeviceRole,
    DeviceSpec,
    HardwareAnchor,
    NetworkSegmentSpec,
    SiteBundle,
    SiteMetadata,
    TopologySpec,
)
from netorch.plugins import ObservedClient, ObservedSsid


def test_layer3_topology_merges_declared_and_inferred_subnets_and_multihomed_nodes() -> None:
    bundle = SiteBundle(
        site=SiteMetadata(site_id="campus", name="Campus Test"),
        topology=TopologySpec(
            devices=[
                DeviceSpec(
                    identity=DeviceIdentity(role_id="gw-main", display_name="Main Gateway"),
                    role=DeviceRole.GATEWAY,
                    domain="wan",
                    management_ip="10.10.0.1",
                ),
                DeviceSpec(
                    identity=DeviceIdentity(
                        role_id="studio-pc",
                        display_name="STUDIO-PC",
                        hardware=HardwareAnchor(mac_address="11:22:33:44:55:01"),
                    ),
                    role=DeviceRole.CRITICAL_ENDPOINT,
                    domain="it",
                    management_ip="10.10.0.81",
                ),
                DeviceSpec(
                    identity=DeviceIdentity(role_id="av-router", display_name="AV Router"),
                    role=DeviceRole.ACCESS_POINT,
                    domain="av_conventional",
                    management_ip="10.10.0.26",
                ),
                DeviceSpec(
                    identity=DeviceIdentity(role_id="milan-sw", display_name="Milan Switch"),
                    role=DeviceRole.AV_SWITCH,
                    domain="av_milan",
                ),
            ],
            networks=[
                NetworkSegmentSpec(
                    network_id="vlan1-it",
                    name="Main IT LAN",
                    cidr="10.10.0.0/24",
                    vlan_id=1,
                    gateway_role_id="gw-main",
                    gateway_ip="10.10.0.1",
                    dhcp_role_id="gw-main",
                    domain="it",
                    internet_access="nat",
                ),
                NetworkSegmentSpec(
                    network_id="vlan2-av",
                    name="Isolated AV",
                    cidr="10.20.0.0/24",
                    vlan_id=2,
                    gateway_role_id="av-router",
                    gateway_ip="10.20.0.1",
                    dhcp_role_id="av-router",
                    domain="av_conventional",
                    internet_access="air_gapped",
                ),
            ],
        ),
    )

    obs = {
        "gw-main": DeviceObservation(role_id="gw-main", status="up"),
        "av-router": DeviceObservation(
            role_id="av-router",
            status="up",
            metrics={"lan_ip": "10.20.0.1", "wan_ip": "10.10.0.26"},
        ),
    }
    clients = [
        # STUDIO-PC's second NIC on AV subnet!
        ObservedClient(
            mac_address="AA:BB:CC:00:00:09",
            ip_address="10.20.0.109",
            name="STUDIO-PC",
            vlan_id=2,
            source_plugin="ddwrt",
        ),
        ObservedClient(
            mac_address="AA:BB:CC:00:00:10",
            ip_address="10.20.0.145",
            name="mixer-ctrl",
            vlan_id=2,
            source_plugin="ddwrt",
        ),
    ]

    ssids = [
        ObservedSsid(
            ssid="Campus_Staff",
            provider_plugin="omada",
            source_role_id="gw-main",
            broadcast_role_ids=["gw-main"],
            bands=["2.4GHz", "5GHz"],
            guest_isolated=False,
            local_access="full_lan",
            internet_access="allowed",
            security="WPA-Personal",
        ),
        ObservedSsid(
            ssid="Campus_Guest",
            provider_plugin="omada",
            source_role_id="gw-main",
            broadcast_role_ids=["gw-main"],
            bands=["2.4GHz", "5GHz"],
            guest_isolated=True,
            local_access="guest_isolated",
            internet_access="allowed",
            security="WPA-Personal",
        ),
        ObservedSsid(
            ssid="Studio_AV",
            provider_plugin="ddwrt",
            source_role_id="av-router",
            broadcast_role_ids=["av-router"],
            bands=["2.4GHz", "5GHz"],
            guest_isolated=False,
            local_access="air_gapped_local_only",
            internet_access="blocked",
            security="WPA2",
        ),
    ]

    l3 = build_layer3_topology(bundle, obs, clients, ssids, revision=4)
    by_id = {n.network_id: n for n in l3.networks}
    assert {"vlan1-it", "vlan2-av", "inferred-milan-avb"} <= set(by_id.keys())

    # Wireless SSIDs map cleanly onto their parent L3 subnet with isolation posture intact
    it_ssids = {s.ssid: s for s in by_id["vlan1-it"].ssids}
    assert "Campus_Staff" in it_ssids
    assert it_ssids["Campus_Staff"].local_access == "full_lan"
    assert "Campus_Guest" in it_ssids
    assert it_ssids["Campus_Guest"].guest_isolated is True
    assert it_ssids["Campus_Guest"].local_access == "guest_isolated"
    assert it_ssids["Campus_Guest"].internet_access == "allowed"

    av_ssids = {s.ssid: s for s in by_id["vlan2-av"].ssids}
    assert "Studio_AV" in av_ssids
    assert av_ssids["Studio_AV"].local_access == "air_gapped_local_only"
    assert av_ssids["Studio_AV"].internet_access == "blocked"

    # Both av-router (WAN .26 + LAN .1) and studio-pc (IT .81 + AV .109) are detected as multi-homed!
    assert "av-router" in l3.multi_homed_roles
    assert "studio-pc" in l3.multi_homed_roles

    av_net = by_id["vlan2-av"]
    assert av_net.internet_access == "air_gapped"
    assert av_net.client_count == 2
    assert any(m.role_id == "studio-pc" and m.ip_address == "10.20.0.109" for m in av_net.members)

    # Check route edges: vlan1-it -> internet (nat), air_gapped link via av-router, dual_homed via studio-pc
    route_types = {r.route_type for r in l3.routes}
    assert "nat" in route_types
    assert "air_gapped" in route_types
    assert "dual_homed" in route_types


def test_layer3_topology_http_endpoint(tmp_path: Path) -> None:
    settings = AppSettings(
        site_dir=Path("./examples/campus-site"),
        data_dir=tmp_path / "data",
        ui_dist_dir=tmp_path / "no-ui",
        read_only=True,
    )
    app = create_app(settings, start_background_loops=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        resp = client.get("/api/v1/topology/layer3")
        assert resp.status_code == 200
        body = resp.json()
        assert "networks" in body
        assert "routes" in body
        assert "multi_homed_roles" in body
        assert len(body["networks"]) >= 1
