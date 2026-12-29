"""Unit tests for the standalone TP-Link JetStream smart/managed switch plugin."""

from __future__ import annotations

import json

import httpx
import pytest

from netorch.models import (
    AssuranceLevel,
    CapabilityKey,
    DeviceIdentity,
    DeviceRole,
    DeviceSpec,
    DriverConfigSpec,
)
from netorch.plugins.tplink_jetstream import (
    TpLinkJetStreamPlugin,
    expand_jetstream_port_range,
    find_pvid_vlan_mismatches,
    parse_jetstream_runtime,
)


def _make_switch() -> DeviceSpec:
    return DeviceSpec(
        identity=DeviceIdentity(role_id="edge-jetstream", display_name="Studio Smart Switch"),
        role=DeviceRole.EDGE_SWITCH,
        domain="it",
        management_ip="10.10.0.25",
        operating_mode="split_it_av",
        driver=DriverConfigSpec(
            name="tplink_jetstream",
            options={"username": "admin", "password": "switch-secret-value"},
        ),
    )


def _mock_jetstream_transport() -> tuple[httpx.MockTransport, dict[str, int]]:
    counters = {"logins": 0, "logouts": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/data/login.json":
            counters["logins"] += 1
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "errorcode": 0,
                    "data": {"_tid_": "tok-abc-123", "usrLvl": 3},
                },
            )
        if path == "/data/logout.json":
            counters["logouts"] += 1
            return httpx.Response(200, json={"success": True, "errorcode": 0})

        assert request.url.params.get("_tid_") == "tok-abc-123"
        if path == "/data/systemSummaryConfig.json":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "hw_version": "TL-SG3428 2.0",
                        "fw_version": "2.0.7 Build 20220606",
                        "mac_address": "AA-BB-CC-00-00-25",
                        "run_time": "10 day - 2 hour - 30 min - 5 sec",
                        "se_number": "SN123456",
                        "fan_flag": 0,
                        "temperature": 80,
                        "spanning_tree_sta": 0,
                        "igmp_snooping_sta": 0,
                        "telnet_sta": 1,
                        "ssh_sta": 0,
                        "snmp_sta": 1,
                    },
                },
            )
        if path == "/data/port.json":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        {"port": "1/0/1", "linkStatus": 1, "speedLink": 3},
                        {"port": "1/0/2", "linkStatus": 0, "speedLink": 0},
                        {"port": "1/0/13", "linkStatus": 1, "speedLink": 2},
                        {"port": "1/0/21", "linkStatus": 1, "speedLink": 3},
                    ],
                },
            )
        if path == "/data/vlanCfg.json":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        {"vlanid": 1, "name": "System-VLAN", "member1": "1/0/1-12,1/0/25-28", "member2": ""},
                        {"vlanid": 2, "name": "Studio_AV", "member1": "1/0/13-24", "member2": ""},
                    ],
                },
            )
        if path == "/data/vlanPortCfg.json":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        {"port": "1/0/1", "pvid": 1, "ingress_check": 1},
                        {"port": "1/0/13", "pvid": 2, "ingress_check": 1},
                        {"port": "1/0/25", "pvid": 2, "ingress_check": 1},  # Mismatch trap!
                    ],
                },
            )
        if path == "/data/swtMacTableCfg.json":
            # 5 MACs on 1/0/1 (trunk/uplink -> filtered out), 2 access MACs on VLAN 2
            rows = [
                {"mac": f"AA-00-00-00-00-0{i}", "port": "1/0/1", "vlanId": 1}
                for i in range(1, 6)
            ] + [
                {"mac": "00-0A-92-01-02-03", "port": "1/0/13", "vlanId": 2},
                {"mac": "7C-2E-0D-04-05-06", "port": "1/0/21", "vlanId": 2},
            ]
            return httpx.Response(200, json={"success": True, "data": rows})

        return httpx.Response(404, json={"success": False, "path": path, "body": json.loads(request.content or b"{}")})

    return httpx.MockTransport(handler), counters


def test_jetstream_parsers_and_pvid_mismatch_detection() -> None:
    assert parse_jetstream_runtime("50 day - 19 hour - 9 min - 25 sec") == (
        50 * 86400 + 19 * 3600 + 9 * 60 + 25
    )
    expanded = expand_jetstream_port_range("1/0/1-3,1/0/25-26")
    assert expanded == {"1/0/1", "1/0/2", "1/0/3", "1/0/25", "1/0/26"}

    mismatches = find_pvid_vlan_mismatches(
        [{"vlanid": 1, "member1": "1/0/1-12,1/0/25-28"}, {"vlanid": 2, "member1": "1/0/13-24"}],
        [{"port": "1/0/1", "pvid": 1, "ingress_check": 1}, {"port": "1/0/25", "pvid": 2, "ingress_check": 1}],
    )
    assert mismatches == [("1/0/25", 2)]


@pytest.mark.asyncio
async def test_jetstream_plugin_observe_clients_issues_and_guaranteed_logout() -> None:
    transport, counters = _mock_jetstream_transport()
    plugin = TpLinkJetStreamPlugin(transport=transport)
    dev = _make_switch()

    # 1. Capability probe verifies 802.1Q VLANs and logs out cleanly
    profiles = await plugin.probe_capabilities(dev, [])
    assert profiles[0].support_for(CapabilityKey.VLAN_8021Q).level == "full"
    assert profiles[0].support_for(CapabilityKey.VLAN_8021Q).assurance == AssuranceLevel.VERIFIED
    assert counters["logins"] == counters["logouts"] == 1

    # 2. Observe extracts uptime, active ports, VLAN-2 access clients (excluding trunk), and 3 advisories
    batch = await plugin.observe(dev, [])
    assert counters["logins"] == counters["logouts"] == 2
    obs = batch.observations[0]
    assert obs.status == "up"
    assert obs.assurance == AssuranceLevel.VERIFIED
    assert obs.uptime_seconds == 10 * 86400 + 2 * 3600 + 30 * 60 + 5
    assert obs.metrics["active_ports"] == 3
    assert obs.metrics["vlan_count"] == 2
    assert "temperature_c" not in obs.metrics  # fan_flag == 0 ignored!

    macs = {c.mac_address: c for c in batch.clients}
    assert set(macs.keys()) == {"00:0A:92:01:02:03", "7C:2E:0D:04:05:06"}
    assert macs["00:0A:92:01:02:03"].port == 13
    assert macs["00:0A:92:01:02:03"].vlan_id == 2

    issue_ids = {i.issue_id for i in batch.issues}
    assert "jetstream-pvid-mismatch:edge-jetstream" in issue_ids
    assert "jetstream-telnet:edge-jetstream" in issue_ids
    assert "jetstream-stp-off:edge-jetstream" in issue_ids

    # 3. test_connection succeeds and logs out
    conn = await plugin.test_connection(dev)
    assert conn.ok is True
    assert "TL-SG3428" in conn.summary
    assert counters["logins"] == counters["logouts"] == 3
