"""Tests for Omada Open API driver auth, -44112 refresh, OC200 probe, and uptime-reset detection."""

from pathlib import Path

import httpx
import pytest

from netorch.config import AppSettings, load_site_bundle
from netorch.drivers import DriverRegistry, OmadaOpenApiDriver
from netorch.drivers.omada import parse_omada_uptime
from netorch.engine import OrchestratorCoordinator
from netorch.models import DeviceIdentity, DeviceRole, DeviceSpec, DriverConfigSpec, HardwareAnchor
from netorch.storage import FlightRecorder


@pytest.mark.asyncio
async def test_omada_token_refresh_and_uptime_reset_detection(tmp_path: Path) -> None:
    state = {"token_calls": 0, "device_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/openapi/authorize/token"):
            state["token_calls"] += 1
            return httpx.Response(
                200,
                json={"errorCode": 0, "result": {"accessToken": f"tok-{state['token_calls']}"}},
            )
        if request.url.path.endswith("/devices"):
            state["device_calls"] += 1
            # First device call returns -44112 (expired token) to verify single-flight refresh
            if state["device_calls"] == 1:
                return httpx.Response(200, json={"errorCode": -44112, "msg": "Access token expired"})
            # Second call (first poll): switch uptime is 10000s
            # Third call (second poll): switch uptime dropped to 120s -> unexpected reboot!
            uptime = 10000 if state["device_calls"] == 2 else 120
            return httpx.Response(
                200,
                json={
                    "errorCode": 0,
                    "result": {
                        "data": [
                            {
                                "mac": "AA-BB-CC-00-00-11",
                                "status": 1,
                                "uptimeLong": uptime,
                                "clientNum": 4,
                                "poeWatts": 12.4,
                                "firmwareVersion": "1.0.0",
                                "model": "SG2428LP",
                                "ip": "10.10.0.21",
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404, json={"errorCode": -1600, "msg": "not found"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as mock_client:
        bundle = load_site_bundle(Path("./examples/campus-site"))
        # Configure controller options for mocked test
        ctrl = bundle.device_map()["edge-controller-pi"]
        ctrl.driver.options = {
            "base_url": "https://mock-omada.local:8043",
            "omadac_id": "omada123",
            "site_id": "site123",
            "client_id": "cid",
            "client_secret": "csec",
        }
        # Avoid live ICMP pings during unit test
        for dev in bundle.topology.devices:
            if dev.driver.name == "ping_probe":
                dev.driver.name = "passive"

        recorder = FlightRecorder(tmp_path / "data")
        registry = DriverRegistry(autoload_entrypoints=True)
        registry.register(OmadaOpenApiDriver(http_client=mock_client))
        coord = OrchestratorCoordinator(bundle, recorder, AppSettings(), plugin_manager=registry)

        # First poll triggers initial auth + -44112 refresh + reads uptime=10000
        await coord.poll_once()
        assert state["token_calls"] == 2
        assert recorder.observations["sw-building-a"].uptime_seconds == 10000

        # Second poll sees uptime drop from 10000 -> 120 -> logs uptime_reset incident!
        await coord.poll_once()
        incidents = recorder.list_incidents(since_hours=1)
        assert any(i.category == "uptime_reset" and i.role_id == "sw-building-a" for i in incidents)
        recorder.close()


@pytest.mark.asyncio
async def test_omada_oc200_capability_warning() -> None:
    driver = OmadaOpenApiDriver()
    oc200 = DeviceSpec(
        identity=DeviceIdentity(
            role_id="ctrl-oc200",
            display_name="OC200 Controller",
            hardware=HardwareAnchor(model="OC200 v1.0"),
        ),
        role=DeviceRole.CONTROLLER,
        driver=DriverConfigSpec(name="omada"),
    )
    profiles = await driver.probe_capabilities(oc200)
    assert any("OC200" in w for w in profiles[0].warnings)


@pytest.mark.asyncio
async def test_omada_site_name_auto_discovery_and_client_listing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/openapi/authorize/token"):
            return httpx.Response(200, json={"errorCode": 0, "result": {"accessToken": "tok-1"}})
        if request.url.path.endswith("/sites"):
            return httpx.Response(
                200,
                json={
                    "errorCode": 0,
                    "result": {
                        "totalRows": 2,
                        "data": [
                            {"siteId": "site-default", "name": "Default"},
                            {"siteId": "site-campus-42", "name": "Main Campus"},
                        ],
                    },
                },
            )
        if request.url.path.endswith("/sites/site-campus-42/devices"):
            return httpx.Response(
                200,
                json={
                    "errorCode": 0,
                    "result": {
                        "totalRows": 1,
                        "data": [
                            {
                                "name": "Core Switch",
                                "model": "SG2428LP",
                                "mac": "AA-BB-CC-00-00-11",
                                "ip": "10.10.0.21",
                                "status": 1,
                                "uptimeLong": 5000,
                            }
                        ],
                    },
                },
            )
        if request.url.path.endswith("/sites/site-campus-42/clients"):
            return httpx.Response(
                200,
                json={
                    "errorCode": 0,
                    "result": {
                        "totalRows": 1,
                        "data": [
                            {
                                "name": "Encoder-1",
                                "mac": "11-22-33-44-55-66",
                                "ip": "10.10.0.81",
                                "wireless": False,
                                "switchName": "Core Switch",
                                "port": 5,
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404, json={"errorCode": -1600, "msg": "not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        driver = OmadaOpenApiDriver(http_client=mock_client)
        diag = await driver.diagnose_connection(
            base_url="https://mock-omada.local:8043",
            omadac_id="omada123",
            client_id="cid",
            client_secret="csec",
            site_name="Main Campus",
        )
        assert diag["ok"] is True
        assert diag["resolved_site_id"] == "site-campus-42"
        assert diag["device_count"] == 1
        assert diag["client_count"] == 1


def test_parse_omada_uptime_strings_and_ints() -> None:
    assert parse_omada_uptime("50day(s) 9h 40m 15s") == 50 * 86400 + 9 * 3600 + 40 * 60 + 15
    assert parse_omada_uptime("11day(s) 1h 21m 35s") == 11 * 86400 + 1 * 3600 + 21 * 60 + 35
    assert parse_omada_uptime("45m 10s") == 45 * 60 + 10
    assert parse_omada_uptime(3600) == 3600
    assert parse_omada_uptime(None) is None
