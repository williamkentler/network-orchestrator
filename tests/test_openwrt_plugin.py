"""Unit tests for the Gold-tier OpenWrt ubus JSON-RPC plugin."""

from __future__ import annotations

import json
from typing import Any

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
from netorch.plugins.openwrt import OpenWrtPlugin, parse_dnsmasq_leases


def _make_openwrt_device() -> DeviceSpec:
    return DeviceSpec(
        identity=DeviceIdentity(role_id="edge-openwrt", display_name="OpenWrt Edge Router"),
        role=DeviceRole.GATEWAY,
        domain="it",
        management_ip="10.10.0.1",
        driver=DriverConfigSpec(
            name="openwrt",
            options={
                "base_url": "https://10.10.0.1",
                "username": "netorch",
                "password": "ubus-test-password",
            },
        ),
    )


def _mock_ubus_transport(*, expire_once: bool = False) -> httpx.MockTransport:
    state = {"logins": 0, "expired_fired": False}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        req_id = body.get("id", 1)
        method = body.get("method")
        params = body.get("params") or []
        session_id = params[0]

        if method == "call" and params[1] == "session" and params[2] == "login":
            state["logins"] += 1
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": [0, {"ubus_rpc_session": f"sess-token-{state['logins']}"}],
                },
            )

        if expire_once and not state["expired_fired"] and session_id == "sess-token-1":
            state["expired_fired"] = True
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": "Access denied"}},
            )

        if method == "list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "system": {},
                        "uci": {},
                        "iwinfo": {},
                        "hostapd.phy0-ap0": {},
                        "network.interface.wan": {},
                    },
                },
            )

        obj, func, args = params[1], params[2], params[3] if len(params) > 3 else {}
        responses: dict[tuple[str, str], Any] = {
            ("system", "board"): {
                "hostname": "campus-openwrt",
                "model": "GL.iNet GL-MT6000",
                "kernel": "6.6.63",
                "release": {"version": "24.10.0", "description": "OpenWrt 24.10.0"},
            },
            ("system", "info"): {
                "uptime": 86400,
                "load": [16384, 8192, 4096],  # 0.25 load avg
                "memory": {"total": 1000000, "free": 600000, "available": 750000},
            },
            ("iwinfo", "devices"): {"devices": ["phy0-ap0"]},
            ("luci-rpc", "getDHCPLeases"): {
                "dhcp_leases": [
                    {"macaddr": "aa:bb:cc:11:22:33", "ipaddr": "10.10.0.50", "hostname": "laptop-1"},
                    {"macaddr": "aa:bb:cc:44:55:66", "ipaddr": "10.10.0.51", "hostname": "wired-pc"},
                ]
            },
            ("hostapd.phy0-ap0", "get_status"): {"ssid": "Campus_Staff"},
            ("hostapd.phy0-ap0", "get_clients"): {
                "clients": {
                    "aa:bb:cc:11:22:33": {"signal": -56, "authorized": True},
                }
            },
            ("network.interface.wan", "status"): {
                "up": True,
                "ipv4-address": [{"address": "203.0.113.10", "mask": 24}],
            },
        }

        if (obj, func) == ("uci", "get"):
            cfg_name = args.get("config")
            if cfg_name == "sqm":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": req_id, "result": [0, {"values": {"eth1": {"enabled": "1"}}}]})
            if cfg_name == "mwan3":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": req_id, "result": [4, {}]})
            if cfg_name == "wireless":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": [
                            0,
                            {
                                "values": {
                                    "ssid": "Old_SSID",
                                    "encryption": "psk2",
                                    "network": "lan",
                                }
                            },
                        ],
                    },
                )

        if (obj, func) in responses:
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": req_id, "result": [0, responses[(obj, func)]]}
            )
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": req_id, "result": [4, {}]})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_openwrt_capabilities_observation_token_refresh_and_planner() -> None:
    plugin = OpenWrtPlugin(transport=_mock_ubus_transport(expire_once=True))
    dev = _make_openwrt_device()

    try:
        # 1. Capability probing verifies VLAN, SQM CAKE, Wi-Fi, and missing mwan3
        profiles = await plugin.probe_capabilities(dev, [])
        assert len(profiles) == 1
        prof = profiles[0]
        assert prof.atomic_rollback is True
        assert prof.support_for(CapabilityKey.ROUTING_VLANS).level == "full"
        assert prof.support_for(CapabilityKey.ROUTING_VLANS).assurance == AssuranceLevel.VERIFIED
        assert prof.support_for(CapabilityKey.QOS_UPLOAD_SHAPING).level == "full"
        assert prof.support_for(CapabilityKey.WLAN_MULTI_SSID).level == "full"
        assert prof.support_for(CapabilityKey.WAN_MULTI_WAN_FAILOVER).level == "none"

        # 2. Observation recovers seamlessly from -32002 session expiry and merges DHCP + hostapd
        batch = await plugin.observe(dev, [])
        assert len(batch.observations) == 1
        obs = batch.observations[0]
        assert obs.status == "up"
        assert obs.assurance == AssuranceLevel.VERIFIED
        assert obs.uptime_seconds == 86400
        assert obs.system is not None
        assert obs.system.memory_pct == 25.0
        assert obs.system.cpu_pct == 25.0
        assert obs.system.firmware_version == "OpenWrt 24.10.0"

        by_mac = {c.mac_address: c for c in batch.clients}
        assert len(by_mac) == 2
        wifi_client = by_mac["AA:BB:CC:11:22:33"]
        assert wifi_client.ip_address == "10.10.0.50"
        assert wifi_client.name == "laptop-1"
        assert wifi_client.wireless is True
        assert wifi_client.ssid == "Campus_Staff"
        assert wifi_client.signal_level == -56

        # 3. Connection test
        conn = await plugin.test_connection(dev)
        assert conn.ok is True
        assert "GL-MT6000" in conn.summary

        # 4. Dry-run IntentPlanner compiles field diff with OpenWrt timed atomic rollback
        plan = await plugin.plan_intent(
            dev,
            domain="wlan_ssid",
            desired_state={"ssid": "Campus_Guest", "encryption": "psk2", "network": "guest"},
        )
        assert plan.supports_atomic_rollback is True
        assert plan.rollback_timeout_seconds == 60
        assert len(plan.diffs) == 2
        assert {d.field for d in plan.diffs} == {"ssid", "network"}
    finally:
        await plugin.shutdown()


def test_parse_dnsmasq_leases() -> None:
    raw = "1735450000 aa:bb:cc:dd:ee:ff 10.10.0.25 tablet *\n1735450000 11:22:33:44:55:66 10.10.0.26 * *\n"
    parsed = parse_dnsmasq_leases(raw)
    assert parsed["AA:BB:CC:DD:EE:FF"] == ("10.10.0.25", "tablet")
    assert parsed["11:22:33:44:55:66"] == ("10.10.0.26", None)
