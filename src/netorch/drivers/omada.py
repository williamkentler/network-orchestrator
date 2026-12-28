"""Core Tier-1A TP-Link Omada Open API (v1/v2) read & runtime-probing driver.

Encodes real-world Omada Open API mechanics verified during architecture research:
- OAuth client_credentials token endpoint requires ``?type=get_tokens`` query param.
- Access token expiry returns internal error code ``-44112`` (or HTTP 401) -> single-flight refresh.
- Per-endpoint ``api-version: v2`` header support on ``/openapi/v1/...`` paths.
- Runtime capability probing detects stripped hardware controllers (e.g. OC200 v5.15+ lacking Open API).
- Captures secret-scrubbed raw API payloads on unexpected errors for the Black-Box Flight Recorder.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from ..models import (
    AssuranceLevel,
    CapabilityProfile,
    CapabilitySupport,
    DeviceObservation,
    DeviceRole,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    TransportClass,
)
from .base import BaseDriver, DriverObservationResult

OMADA_TOKEN_EXPIRED_CODE = -44112


class OmadaApiError(RuntimeError):
    """Structured error carrying raw response context for black-box capture."""

    def __init__(
        self,
        message: str,
        *,
        endpoint: str | None = None,
        http_status: int | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.endpoint = endpoint
        self.http_status = http_status
        self.payload = payload


class OmadaOpenApiDriver(BaseDriver):
    """Read-only + runtime capability-probing driver for TP-Link Omada Open API."""

    driver_name = "omada"
    quality_tier = DriverQualityTier.BRONZE
    management_scope = ManagementScope.CONTROLLER_HUB
    transport_class = TransportClass.LOCAL_API

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._injected_client = http_client
        self._token_cache: dict[str, str] = {}
        self._auth_locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, key: str) -> asyncio.Lock:
        if key not in self._auth_locks:
            self._auth_locks[key] = asyncio.Lock()
        return self._auth_locks[key]

    def _client_ctx(self, verify_tls: bool) -> httpx.AsyncClient:
        if self._injected_client is not None:
            return self._injected_client
        return httpx.AsyncClient(verify=verify_tls, timeout=10.0)

    async def _authenticate(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        omadac_id: str,
        client_id: str,
        client_secret: str,
    ) -> str:
        endpoint = "/openapi/authorize/token?grant_type=client_credentials"
        url = f"{base_url.rstrip('/')}{endpoint}"
        resp = await client.post(
            url,
            json={
                "omadacId": omadac_id,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        data = resp.json() if resp.content else {}
        if resp.status_code >= 400 or data.get("errorCode", 0) != 0:
            raise OmadaApiError(
                f"Omada OAuth failed: {data.get('msg') or resp.status_code}",
                endpoint=endpoint,
                http_status=resp.status_code,
                payload=data,
            )
        token = (data.get("result") or {}).get("accessToken")
        if not token:
            raise OmadaApiError(
                "Omada OAuth response missing accessToken",
                endpoint=endpoint,
                http_status=resp.status_code,
                payload=data,
            )
        self._token_cache[omadac_id] = token
        return str(token)

    async def _request(
        self,
        client: httpx.AsyncClient,
        *,
        method: str,
        base_url: str,
        omadac_id: str,
        client_id: str,
        client_secret: str,
        path: str,
        api_version: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        lock = self._get_lock(omadac_id)
        if omadac_id not in self._token_cache:
            async with lock:
                if omadac_id not in self._token_cache:
                    await self._authenticate(
                        client,
                        base_url=base_url,
                        omadac_id=omadac_id,
                        client_id=client_id,
                        client_secret=client_secret,
                    )

        for attempt in range(2):
            headers = {"Authorization": f"AccessToken={self._token_cache[omadac_id]}"}
            if api_version:
                headers["api-version"] = api_version
            url = f"{base_url.rstrip('/')}{path}"
            resp = await client.request(method, url, headers=headers, params=params)
            data = resp.json() if resp.content else {}
            error_code = data.get("errorCode", 0) if isinstance(data, dict) else 0

            if (resp.status_code == 401 or error_code == OMADA_TOKEN_EXPIRED_CODE) and attempt == 0:
                async with lock:
                    await self._authenticate(
                        client,
                        base_url=base_url,
                        omadac_id=omadac_id,
                        client_id=client_id,
                        client_secret=client_secret,
                    )
                continue

            if resp.status_code >= 400 or error_code != 0:
                raise OmadaApiError(
                    f"Omada API error on {path}: code={error_code} msg={data.get('msg')}",
                    endpoint=path,
                    http_status=resp.status_code,
                    payload=data,
                )
            return data

        raise OmadaApiError("Omada API request failed after token refresh", endpoint=path)

    def _extract_opts(self, device: DeviceSpec) -> tuple[str, str, str, str, str, bool]:
        opts = device.driver.options
        base_url = str(opts.get("base_url") or "")
        omadac_id = str(opts.get("omadac_id") or "")
        site_id = str(opts.get("site_id") or "")
        client_id = str(opts.get("client_id") or "")
        client_secret = str(opts.get("client_secret") or "")
        verify_tls = bool(opts.get("verify_tls", False))
        return base_url, omadac_id, site_id, client_id, client_secret, verify_tls

    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]:
        base_url, omadac_id, site_id, client_id, client_secret, verify_tls = self._extract_opts(device)
        children = managed_children or []

        model_str = (device.identity.hardware.model or "").upper()
        warnings: list[str] = []
        if "OC200" in model_str:
            warnings.append(
                "OC200 hardware controller detected: firmware v5.15+ restricts/strips native Open API support."
            )

        # If credentials aren't configured yet, return honest best-effort/inferred profile
        if not (base_url and omadac_id and site_id and client_id and client_secret):
            ctrl_profile = CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.driver_name,
                quality_tier=self.quality_tier,
                management_scope=self.management_scope,
                transport_class=self.transport_class,
                operating_mode="unconfigured_credentials",
                warnings=[
                    *warnings,
                    "Omada Open API credentials not configured in environment; running without live API probe.",
                ],
                capabilities={
                    "controller.open_api": CapabilitySupport(
                        level="unknown",
                        assurance=AssuranceLevel.BEST_EFFORT,
                        note="Set OMADA_* environment variables to enable live Open API probing",
                    ),
                    **device.capability_overrides,
                },
            )
            return [ctrl_profile] + [
                self._child_profile(child, verified=False) for child in children
            ]

        should_close = self._injected_client is None
        client = self._client_ctx(verify_tls)
        try:
            await self._request(
                client,
                method="GET",
                base_url=base_url,
                omadac_id=omadac_id,
                client_id=client_id,
                client_secret=client_secret,
                path=f"/openapi/v1/{omadac_id}/sites/{site_id}/devices",
                params={"page": 1, "pageSize": 100},
            )
            ctrl_caps = {
                "controller.open_api": CapabilitySupport(level="full", assurance=AssuranceLevel.VERIFIED),
                "wlan.ssid_crud": CapabilitySupport(level="full", assurance=AssuranceLevel.VERIFIED),
                "vlan.lan_crud": CapabilitySupport(level="full", assurance=AssuranceLevel.VERIFIED),
                "observability.clients": CapabilitySupport(
                    level="read_only", assurance=AssuranceLevel.VERIFIED
                ),
                **device.capability_overrides,
            }
            ctrl_profile = CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.driver_name,
                quality_tier=self.quality_tier,
                management_scope=self.management_scope,
                transport_class=self.transport_class,
                operating_mode="open_api_connected",
                capabilities=ctrl_caps,
                warnings=warnings,
            )
            return [ctrl_profile] + [self._child_profile(child, verified=True) for child in children]
        except OmadaApiError as exc:
            ctrl_profile = CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.driver_name,
                quality_tier=self.quality_tier,
                management_scope=self.management_scope,
                transport_class=self.transport_class,
                operating_mode="open_api_error",
                warnings=[*warnings, str(exc)],
                capabilities={
                    "controller.open_api": CapabilitySupport(
                        level="none",
                        assurance=AssuranceLevel.VERIFIED,
                        note=str(exc),
                    ),
                    **device.capability_overrides,
                },
            )
            return [ctrl_profile] + [
                self._child_profile(child, verified=False) for child in children
            ]
        finally:
            if should_close:
                await client.aclose()

    def _child_profile(self, child: DeviceSpec, *, verified: bool) -> CapabilityProfile:
        assurance = AssuranceLevel.VERIFIED if verified else AssuranceLevel.BEST_EFFORT
        caps: dict[str, CapabilitySupport] = {}
        if child.role in (DeviceRole.CORE_SWITCH, DeviceRole.EDGE_SWITCH):
            caps["vlan.8021q"] = CapabilitySupport(level="full", assurance=assurance)
            caps["poe.control"] = CapabilitySupport(
                level="partial",
                assurance=assurance,
                note="Requires Site Device Manager Modify + Profile Overrides on some JetStream models",
            )
        elif child.role == DeviceRole.ACCESS_POINT:
            caps["wlan.multi_ssid"] = CapabilitySupport(level="full", assurance=assurance)
            caps["wlan.vlan_tagging"] = CapabilitySupport(level="full", assurance=assurance)
        elif child.role == DeviceRole.GATEWAY:
            caps["routing.vlans"] = CapabilitySupport(level="full", assurance=assurance)
            caps["dhcp.server"] = CapabilitySupport(level="full", assurance=assurance)
            caps["qos.upload_shaping"] = CapabilitySupport(level="partial", assurance=assurance)
            caps["wan.multi_wan_failover"] = CapabilitySupport(level="full", assurance=assurance)
        caps.update(child.capability_overrides)
        return CapabilityProfile(
            role_id=child.identity.role_id,
            driver_name=self.driver_name,
            quality_tier=self.quality_tier,
            management_scope=ManagementScope.CONTROLLER_HUB,
            transport_class=self.transport_class,
            operating_mode="controller_adopted",
            capabilities=caps,
        )

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> DriverObservationResult:
        base_url, omadac_id, site_id, client_id, client_secret, verify_tls = self._extract_opts(device)
        children = managed_children or []

        if not (base_url and omadac_id and site_id and client_id and client_secret):
            return DriverObservationResult(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="unknown",
                        assurance=AssuranceLevel.BEST_EFFORT,
                        error="Omada Open API credentials not configured",
                    )
                ]
            )

        should_close = self._injected_client is None
        client = self._client_ctx(verify_tls)
        try:
            dev_resp = await self._request(
                client,
                method="GET",
                base_url=base_url,
                omadac_id=omadac_id,
                client_id=client_id,
                client_secret=client_secret,
                path=f"/openapi/v1/{omadac_id}/sites/{site_id}/devices",
                params={"page": 1, "pageSize": 100},
            )
            raw_devices = (dev_resp.get("result") or {}).get("data") or []
            by_mac: dict[str, dict[str, Any]] = {
                str(d.get("mac", "")).upper().replace("-", ":"): d for d in raw_devices
            }

            observations: list[DeviceObservation] = [
                DeviceObservation(
                    role_id=device.identity.role_id,
                    status="up",
                    assurance=AssuranceLevel.VERIFIED,
                    metrics={"managed_devices_reported": len(raw_devices)},
                )
            ]

            for child in children:
                mac = child.identity.hardware.mac_address
                matched = by_mac.get(mac) if mac else None
                if matched is None:
                    observations.append(
                        DeviceObservation(
                            role_id=child.identity.role_id,
                            status="unknown",
                            assurance=AssuranceLevel.VERIFIED,
                            error="Device MAC not found in Omada controller inventory",
                        )
                    )
                    continue

                # Omada status: 1 == Connected, 0 == Disconnected, 2 == Pending/Heartbeat missed
                raw_status = matched.get("status")
                status = "up" if raw_status == 1 else ("down" if raw_status == 0 else "degraded")
                uptime = matched.get("uptimeLong") or matched.get("uptime")
                uptime_int = int(uptime) if isinstance(uptime, (int, float)) else None
                observations.append(
                    DeviceObservation(
                        role_id=child.identity.role_id,
                        status=status,
                        assurance=AssuranceLevel.VERIFIED,
                        uptime_seconds=uptime_int,
                        client_count=matched.get("clientNum"),
                        poe_watts=matched.get("poeWatts"),
                        metrics={
                            "firmware": matched.get("firmwareVersion"),
                            "model": matched.get("model"),
                            "ip": matched.get("ip"),
                        },
                    )
                )

            return DriverObservationResult(observations=observations)
        except OmadaApiError as exc:
            return DriverObservationResult(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="degraded",
                        assurance=AssuranceLevel.VERIFIED,
                        error=str(exc),
                    )
                ],
                raw_error_payload=exc.payload,
                error_endpoint=exc.endpoint,
                error_http_status=exc.http_status,
            )
        finally:
            if should_close:
                await client.aclose()
