"""Built-in Tier-1A TP-Link Omada Open API (v1/v2) Controller Hub plugin.

Implements:
- ``CapabilityProber`` (runtime Open API probe + OC200 v5.15+ detection)
- ``StateObserver`` (batched controller + managed switch/AP polling, string uptime parsing,
  linkSpeed/uplink/CPU/Mem extraction, redacted error snapshots)
- ``ClientSource`` (normalized active wired/wireless clients across all managed Omada sites)
"""

from __future__ import annotations

import asyncio
import re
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
from ..redaction import redact_data
from .contracts import BasePlugin, ObservationBatch, ObservedClient, PluginManifest

OMADA_TOKEN_EXPIRED_CODE = -44112
OMADA_RATE_LIMIT_CODE = -7132

_OMADA_LINK_SPEED_MBPS = {
    1: 10,
    2: 100,
    3: 1000,
    4: 2500,
    5: 10000,
}

_UPTIME_DAYS_RE = re.compile(r"(\d+)\s*day", re.IGNORECASE)
_UPTIME_HOURS_RE = re.compile(r"(\d+)\s*h", re.IGNORECASE)
_UPTIME_MINS_RE = re.compile(r"(\d+)\s*m", re.IGNORECASE)
_UPTIME_SECS_RE = re.compile(r"(\d+)\s*s", re.IGNORECASE)


def parse_omada_uptime(raw: Any) -> int | None:
    """Parse Omada uptime values (int seconds or strings like '50day(s) 9h 40m 15s')."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return int(raw)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.isdigit():
        return int(text)
    days = int(m.group(1)) if (m := _UPTIME_DAYS_RE.search(text)) else 0
    hours = int(m.group(1)) if (m := _UPTIME_HOURS_RE.search(text)) else 0
    mins = int(m.group(1)) if (m := _UPTIME_MINS_RE.search(text)) else 0
    secs = int(m.group(1)) if (m := _UPTIME_SECS_RE.search(text)) else 0
    if days or hours or mins or secs:
        return days * 86400 + hours * 3600 + mins * 60 + secs
    return None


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


class OmadaOpenApiPlugin(BasePlugin):
    """TP-Link Omada Open API Controller Hub plugin."""

    manifest = PluginManifest(
        plugin_id="omada",
        display_name="TP-Link Omada Controller (Open API)",
        version="0.1.0",
        description="Controller Hub integration for TP-Link Omada Open API v1/v2 (Software, OC300, Cloud).",
        quality_tier=DriverQualityTier.BRONZE,
        management_scope=ManagementScope.CONTROLLER_HUB,
        transport_class=TransportClass.LOCAL_API,
        supports_atomic_rollback=False,
    )

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._injected_client = http_client
        self._token_cache: dict[str, str] = {}
        self._site_id_cache: dict[tuple[str, str], str] = {}
        self._auth_locks: dict[str, asyncio.Lock] = {}
        self._clients_by_controller: dict[str, list[ObservedClient]] = {}

    def cached_clients(self) -> list[ObservedClient]:
        """ClientSource trait: return normalized active clients across all observed controllers."""
        out: list[ObservedClient] = []
        for clients in self._clients_by_controller.values():
            out.extend(clients)
        return out

    def _get_lock(self, key: str) -> asyncio.Lock:
        if key not in self._auth_locks:
            self._auth_locks[key] = asyncio.Lock()
        return self._auth_locks[key]

    def _client_ctx(self, verify_tls: bool) -> httpx.AsyncClient:
        if self._injected_client is not None:
            return self._injected_client
        return httpx.AsyncClient(verify=verify_tls, timeout=12.0)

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
        self._token_cache[omadac_id] = str(token)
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
        api_key: str | None = None,
        api_version: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        lock = self._get_lock(omadac_id)
        if not api_key and omadac_id not in self._token_cache:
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
            headers = (
                {"Authorization": f"AccessToken={api_key}"}
                if api_key
                else {"Authorization": f"AccessToken={self._token_cache[omadac_id]}"}
            )
            if api_version:
                headers["api-version"] = api_version
            url = f"{base_url.rstrip('/')}{path}"
            resp = await client.request(method, url, headers=headers, params=params)
            data = resp.json() if resp.content else {}
            error_code = data.get("errorCode", 0) if isinstance(data, dict) else 0

            if (
                not api_key
                and (resp.status_code == 401 or error_code == OMADA_TOKEN_EXPIRED_CODE)
                and attempt == 0
            ):
                async with lock:
                    await self._authenticate(
                        client,
                        base_url=base_url,
                        omadac_id=omadac_id,
                        client_id=client_id,
                        client_secret=client_secret,
                    )
                continue

            if resp.status_code == 429 or error_code == OMADA_RATE_LIMIT_CODE:
                raise OmadaApiError(
                    f"Omada API rate-limited on {path} (code={error_code})",
                    endpoint=path,
                    http_status=resp.status_code,
                    payload=data,
                )

            if resp.status_code >= 400 or error_code != 0:
                raise OmadaApiError(
                    f"Omada API error on {path}: code={error_code} msg={data.get('msg')}",
                    endpoint=path,
                    http_status=resp.status_code,
                    payload=data,
                )
            return data

        raise OmadaApiError("Omada API request failed after token refresh", endpoint=path)

    async def _paginated_get(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        omadac_id: str,
        client_id: str,
        client_secret: str,
        path: str,
        api_key: str | None = None,
        api_version: str | None = None,
        page_size: int = 100,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            resp = await self._request(
                client,
                method="GET",
                base_url=base_url,
                omadac_id=omadac_id,
                client_id=client_id,
                client_secret=client_secret,
                path=path,
                api_key=api_key,
                api_version=api_version,
                params={"page": page, "pageSize": page_size},
            )
            result = resp.get("result") or {}
            page_items = result.get("data") if isinstance(result, dict) else result
            if not isinstance(page_items, list):
                break
            items.extend(page_items)
            total_rows = result.get("totalRows") if isinstance(result, dict) else None
            if len(page_items) < page_size or (
                isinstance(total_rows, int) and len(items) >= total_rows
            ):
                break
        return items

    async def _resolve_site_id(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        omadac_id: str,
        site_id: str,
        site_name: str,
        client_id: str,
        client_secret: str,
        api_key: str | None = None,
    ) -> str:
        if site_id:
            return site_id
        cache_key = (omadac_id, site_name.lower())
        if cache_key in self._site_id_cache:
            return self._site_id_cache[cache_key]

        sites = await self._paginated_get(
            client,
            base_url=base_url,
            omadac_id=omadac_id,
            client_id=client_id,
            client_secret=client_secret,
            api_key=api_key,
            path=f"/openapi/v1/{omadac_id}/sites",
        )
        if not sites:
            raise OmadaApiError(
                "No sites returned by Omada controller",
                endpoint=f"/openapi/v1/{omadac_id}/sites",
            )
        chosen: dict[str, Any] | None = None
        if site_name:
            for s in sites:
                if str(s.get("name", "")).strip().lower() == site_name.strip().lower():
                    chosen = s
                    break
        if chosen is None:
            chosen = sites[0]
        resolved = str(chosen.get("siteId") or chosen.get("id") or "")
        if not resolved:
            raise OmadaApiError(
                "Omada site object missing siteId",
                endpoint=f"/openapi/v1/{omadac_id}/sites",
                payload=chosen,
            )
        self._site_id_cache[cache_key] = resolved
        return resolved

    def _extract_opts(self, device: DeviceSpec) -> dict[str, Any]:
        opts = device.driver.options
        return {
            "base_url": str(opts.get("base_url") or "").strip(),
            "omadac_id": str(opts.get("omadac_id") or "").strip(),
            "site_id": str(opts.get("site_id") or "").strip(),
            "site_name": str(opts.get("site_name") or "").strip(),
            "client_id": str(opts.get("client_id") or "").strip(),
            "client_secret": str(opts.get("client_secret") or "").strip(),
            "api_key": str(opts.get("api_key") or "").strip() or None,
            "verify_tls": bool(opts.get("verify_tls", False)),
        }

    def _has_credentials(self, o: dict[str, Any]) -> bool:
        if not (o["base_url"] and o["omadac_id"]):
            return False
        return bool(o["api_key"] or (o["client_id"] and o["client_secret"]))

    async def diagnose_connection(
        self,
        *,
        base_url: str,
        omadac_id: str,
        client_id: str = "",
        client_secret: str = "",
        api_key: str | None = None,
        site_id: str = "",
        site_name: str = "",
        verify_tls: bool = False,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        """Interactive diagnostic probe used by ``netorch omada-probe``."""
        should_close = self._injected_client is None
        client = self._client_ctx(verify_tls)
        try:
            sites = await self._paginated_get(
                client,
                base_url=base_url,
                omadac_id=omadac_id,
                client_id=client_id,
                client_secret=client_secret,
                api_key=api_key,
                path=f"/openapi/v1/{omadac_id}/sites",
            )
            resolved_site_id = await self._resolve_site_id(
                client,
                base_url=base_url,
                omadac_id=omadac_id,
                site_id=site_id,
                site_name=site_name,
                client_id=client_id,
                client_secret=client_secret,
                api_key=api_key,
            )
            devices = await self._paginated_get(
                client,
                base_url=base_url,
                omadac_id=omadac_id,
                client_id=client_id,
                client_secret=client_secret,
                api_key=api_key,
                path=f"/openapi/v1/{omadac_id}/sites/{resolved_site_id}/devices",
            )
            clients = await self._paginated_get(
                client,
                base_url=base_url,
                omadac_id=omadac_id,
                client_id=client_id,
                client_secret=client_secret,
                api_key=api_key,
                path=f"/openapi/v1/{omadac_id}/sites/{resolved_site_id}/clients",
            )
            summary: dict[str, Any] = {
                "ok": True,
                "omadac_id": omadac_id,
                "resolved_site_id": resolved_site_id,
                "sites": [
                    {"siteId": s.get("siteId") or s.get("id"), "name": s.get("name")}
                    for s in sites
                ],
                "device_count": len(devices),
                "devices": [
                    {
                        "name": d.get("name"),
                        "model": d.get("model"),
                        "mac": d.get("mac"),
                        "ip": d.get("ip"),
                        "status": d.get("status"),
                        "firmware": d.get("firmwareVersion"),
                        "uptime": d.get("uptimeLong") or d.get("uptime"),
                        "uptime_seconds": parse_omada_uptime(
                            d.get("uptimeLong") if d.get("uptimeLong") is not None else d.get("uptime")
                        ),
                        "clients": d.get("clientNum") if d.get("clientNum") is not None else d.get("userNum"),
                        "poe_watts": d.get("poeWatts") if d.get("poeWatts") is not None else d.get("poePower"),
                    }
                    for d in devices
                ],
                "client_count": len(clients),
            }
            if include_raw:
                summary["raw_devices_sample"] = devices[:2]
                summary["raw_clients_sample"] = clients[:2]
            return redact_data(summary)
        finally:
            if should_close:
                await client.aclose()

    async def probe_capabilities(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> list[CapabilityProfile]:
        o = self._extract_opts(device)
        children = managed_children or []

        model_str = (device.identity.hardware.model or "").upper()
        warnings: list[str] = []
        if "OC200" in model_str:
            warnings.append(
                "OC200 hardware controller detected: firmware v5.15+ restricts/strips native Open API support."
            )

        if not self._has_credentials(o):
            ctrl_profile = CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                quality_tier=self.manifest.quality_tier,
                management_scope=self.manifest.management_scope,
                transport_class=self.manifest.transport_class,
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
        client = self._client_ctx(o["verify_tls"])
        try:
            site_id = await self._resolve_site_id(
                client,
                base_url=o["base_url"],
                omadac_id=o["omadac_id"],
                site_id=o["site_id"],
                site_name=o["site_name"],
                client_id=o["client_id"],
                client_secret=o["client_secret"],
                api_key=o["api_key"],
            )
            await self._paginated_get(
                client,
                base_url=o["base_url"],
                omadac_id=o["omadac_id"],
                client_id=o["client_id"],
                client_secret=o["client_secret"],
                api_key=o["api_key"],
                path=f"/openapi/v1/{o['omadac_id']}/sites/{site_id}/devices",
                max_pages=1,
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
                driver_name=self.manifest.plugin_id,
                quality_tier=self.manifest.quality_tier,
                management_scope=self.manifest.management_scope,
                transport_class=self.manifest.transport_class,
                operating_mode="open_api_connected",
                capabilities=ctrl_caps,
                warnings=warnings,
            )
            return [ctrl_profile] + [self._child_profile(child, verified=True) for child in children]
        except (OmadaApiError, httpx.HTTPError) as exc:
            ctrl_profile = CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                quality_tier=self.manifest.quality_tier,
                management_scope=self.manifest.management_scope,
                transport_class=self.manifest.transport_class,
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
            driver_name=self.manifest.plugin_id,
            quality_tier=self.manifest.quality_tier,
            management_scope=ManagementScope.CONTROLLER_HUB,
            transport_class=self.manifest.transport_class,
            operating_mode="controller_adopted",
            capabilities=caps,
        )

    async def observe(
        self, device: DeviceSpec, managed_children: list[DeviceSpec] | None = None
    ) -> ObservationBatch:
        o = self._extract_opts(device)
        children = managed_children or []

        if not self._has_credentials(o):
            return ObservationBatch(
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
        client = self._client_ctx(o["verify_tls"])
        try:
            site_id = await self._resolve_site_id(
                client,
                base_url=o["base_url"],
                omadac_id=o["omadac_id"],
                site_id=o["site_id"],
                site_name=o["site_name"],
                client_id=o["client_id"],
                client_secret=o["client_secret"],
                api_key=o["api_key"],
            )
            raw_devices = await self._paginated_get(
                client,
                base_url=o["base_url"],
                omadac_id=o["omadac_id"],
                client_id=o["client_id"],
                client_secret=o["client_secret"],
                api_key=o["api_key"],
                path=f"/openapi/v1/{o['omadac_id']}/sites/{site_id}/devices",
            )

            raw_clients: list[dict[str, Any]] = []
            normalized_clients: list[ObservedClient] = []
            try:
                raw_clients = await self._paginated_get(
                    client,
                    base_url=o["base_url"],
                    omadac_id=o["omadac_id"],
                    client_id=o["client_id"],
                    client_secret=o["client_secret"],
                    api_key=o["api_key"],
                    path=f"/openapi/v1/{o['omadac_id']}/sites/{site_id}/clients",
                )
                for c in raw_clients:
                    mac_norm = str(c.get("mac", "")).upper().replace("-", ":")
                    if not mac_norm:
                        continue
                    normalized_clients.append(
                        ObservedClient(
                            mac_address=mac_norm,
                            ip_address=str(c.get("ip")) if c.get("ip") else None,
                            name=str(c.get("name") or c.get("hostName") or "") or None,
                            wireless=bool(c.get("wireless")),
                            ssid=str(c.get("ssid")) if c.get("ssid") else None,
                            ap_name=str(c.get("apName")) if c.get("apName") else None,
                            switch_name=str(c.get("switchName")) if c.get("switchName") else None,
                            switch_mac=str(c.get("switchMac", "")).upper().replace("-", ":") or None,
                            port=int(c["port"]) if isinstance(c.get("port"), int) else None,
                            vlan_id=int(c["vid"]) if isinstance(c.get("vid"), int) else None,
                            signal_level=int(c["signalLevel"])
                            if isinstance(c.get("signalLevel"), (int, float))
                            else None,
                            uptime_seconds=parse_omada_uptime(c.get("uptime")),
                            active=bool(c.get("active", True)),
                            source_plugin=self.manifest.plugin_id,
                        )
                    )
                self._clients_by_controller[device.identity.role_id] = normalized_clients
            except (OmadaApiError, httpx.HTTPError):
                pass

            client_counts_by_parent_mac: dict[str, int] = {}
            for c in raw_clients:
                for key in ("apMac", "switchMac", "gatewayMac"):
                    pmac = c.get(key)
                    if pmac:
                        norm = str(pmac).upper().replace("-", ":")
                        client_counts_by_parent_mac[norm] = client_counts_by_parent_mac.get(norm, 0) + 1

            by_mac: dict[str, dict[str, Any]] = {
                str(d.get("mac", "")).upper().replace("-", ":"): d for d in raw_devices
            }

            observations: list[DeviceObservation] = [
                DeviceObservation(
                    role_id=device.identity.role_id,
                    status="up",
                    assurance=AssuranceLevel.VERIFIED,
                    client_count=len(raw_clients),
                    metrics={
                        "site_id": site_id,
                        "managed_devices_reported": len(raw_devices),
                        "active_clients_reported": len(raw_clients),
                    },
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

                raw_status = matched.get("status")
                status = "up" if raw_status == 1 else ("down" if raw_status == 0 else "degraded")
                uptime_raw = (
                    matched.get("uptimeLong")
                    if matched.get("uptimeLong") is not None
                    else matched.get("uptime")
                )
                uptime_int = parse_omada_uptime(uptime_raw)
                reported_clients = (
                    matched.get("clientNum")
                    if matched.get("clientNum") is not None
                    else matched.get("userNum")
                )
                if reported_clients is None and mac:
                    reported_clients = client_counts_by_parent_mac.get(mac, 0)
                poe_val = (
                    matched.get("poeWatts")
                    if matched.get("poeWatts") is not None
                    else matched.get("poePower")
                )
                link_speed_code = matched.get("linkSpeed")
                link_speed_mbps = (
                    _OMADA_LINK_SPEED_MBPS.get(int(link_speed_code))
                    if isinstance(link_speed_code, (int, float))
                    else None
                )
                observations.append(
                    DeviceObservation(
                        role_id=child.identity.role_id,
                        status=status,
                        assurance=AssuranceLevel.VERIFIED,
                        uptime_seconds=uptime_int,
                        client_count=int(reported_clients) if reported_clients is not None else None,
                        poe_watts=float(poe_val) if isinstance(poe_val, (int, float)) else None,
                        metrics={
                            "firmware": matched.get("firmwareVersion"),
                            "model": matched.get("model"),
                            "ip": matched.get("ip"),
                            "uptime_display": str(uptime_raw) if uptime_raw is not None else None,
                            "cpu_util": matched.get("cpuUtil"),
                            "mem_util": matched.get("memUtil"),
                            "uplink_device_name": matched.get("uplinkDeviceName"),
                            "uplink_device_mac": matched.get("uplinkDeviceMac"),
                            "uplink_device_port": matched.get("uplinkDevicePort"),
                            "link_speed_mbps": link_speed_mbps,
                            "switch_consistent": matched.get("switchConsistent"),
                        },
                    )
                )

            return ObservationBatch(observations=observations, clients=normalized_clients)
        except OmadaApiError as exc:
            return ObservationBatch(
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
        except httpx.HTTPError as exc:
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="down",
                        assurance=AssuranceLevel.VERIFIED,
                        error=f"Omada HTTP transport error: {exc}",
                    )
                ]
            )
        finally:
            if should_close:
                await client.aclose()


def create_plugin() -> OmadaOpenApiPlugin:
    return OmadaOpenApiPlugin()
