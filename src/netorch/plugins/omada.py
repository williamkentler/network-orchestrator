"""Built-in Tier-1A TP-Link Omada Open API (v1/v2) Controller Hub plugin.

Hardened features:
- Persistent pooled ``httpx.AsyncClient`` managed via ``startup()``/``shutdown()``.
- Token & site caches keyed by ``(base_url, omadac_id, client_id)`` with double-checked refresh.
- Catches non-JSON 502/503 HTML error bodies cleanly instead of crashing the poll sweep.
- Emits typed ``SystemObservation``, ``UplinkObservation``, ``ObservedClient``, and ``PluginIssue``.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ..models import (
    AssuranceLevel,
    CapabilityKey,
    CapabilityProfile,
    CapabilitySupport,
    DeviceObservation,
    DeviceRole,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    PluginIssue,
    SystemObservation,
    TransportClass,
    UplinkObservation,
)
from ..redaction import redact_data, redact_text
from .contracts import (
    BasePlugin,
    ConnectionTestResult,
    ObservationBatch,
    ObservedClient,
    ObservedSsid,
    PluginError,
    PluginManifest,
)

OMADA_TOKEN_EXPIRED_CODE = -44112
OMADA_RATE_LIMIT_CODE = -7132

_OMADA_LINK_SPEED_MBPS = {1: 10, 2: 100, 3: 1000, 4: 2500, 5: 10000}
_OMADA_SECURITY_MAP = {
    0: "Open",
    1: "WEP",
    2: "WPA-Enterprise",
    3: "WPA-Personal",
    4: "PPSK",
    5: "PPSK-RADIUS",
}


def _decode_omada_bands(band_mask: Any) -> list[str]:
    if not isinstance(band_mask, int):
        return []
    bands: list[str] = []
    if band_mask & 1:
        bands.append("2.4GHz")
    if band_mask & 2:
        bands.append("5GHz")
    if band_mask & 4:
        bands.append("6GHz")
    return bands
_UPTIME_DAYS_RE = re.compile(r"(\d+)\s*day", re.IGNORECASE)
_UPTIME_HOURS_RE = re.compile(r"(\d+)\s*h", re.IGNORECASE)
_UPTIME_MINS_RE = re.compile(r"(\d+)\s*m", re.IGNORECASE)
_UPTIME_SECS_RE = re.compile(r"(\d+)\s*s", re.IGNORECASE)


class OmadaPluginConfig(BaseModel):
    """Typed schema exported for UI forms and check-site validation."""

    base_url: str = Field(..., description="Omada Controller URL, e.g. https://127.0.0.1:8043")
    omadac_id: str = Field(..., description="Omada Controller ID (omadacId)")
    site_id: str = Field(default="", description="Optional siteId (leave blank to match site_name)")
    site_name: str = Field(default="Default", description="Site name used to auto-discover siteId")
    client_id: str = Field(default="", json_schema_extra={"x-env-var-only": True})
    client_secret: str = Field(
        default="", json_schema_extra={"x-secret": True, "x-env-var-only": True}
    )
    api_key: str = Field(default="", json_schema_extra={"x-secret": True, "x-env-var-only": True})
    verify_tls: bool = Field(default=False, description="Verify TLS certificate of controller")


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


class OmadaApiError(PluginError):
    """Structured error carrying raw response context for black-box capture."""

    code = "omada_api_error"

    def __init__(
        self,
        message: str,
        *,
        endpoint: str | None = None,
        http_status: int | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(
            message, endpoint=endpoint, transport_status=http_status, raw_payload=payload
        )
        self.http_status = http_status
        self.payload = payload


def _safe_json(resp: httpx.Response, *, endpoint: str) -> dict[str, Any]:
    if not resp.content:
        return {}
    try:
        parsed = resp.json()
    except ValueError as exc:
        raise OmadaApiError(
            f"Non-JSON response from Omada on {endpoint} (HTTP {resp.status_code})",
            endpoint=endpoint,
            http_status=resp.status_code,
            payload={"body_preview": redact_text(resp.text[:500])},
        ) from exc
    if not isinstance(parsed, dict):
        raise OmadaApiError(
            f"Unexpected JSON type from Omada on {endpoint}",
            endpoint=endpoint,
            http_status=resp.status_code,
            payload={"raw": parsed},
        )
    return parsed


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
        supports_burst_mode=True,
        default_poll_interval_seconds=30,
        min_poll_interval_seconds=2,
        default_timeout_seconds=20.0,
        max_concurrency=2,
        config_schema=OmadaPluginConfig.model_json_schema(),
    )

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._injected_client = http_client
        self._pooled_clients: dict[bool, httpx.AsyncClient] = {}
        self._token_cache: dict[tuple[str, str, str], str] = {}
        self._site_id_cache: dict[tuple[str, str, str], str] = {}
        self._auth_locks: dict[tuple[str, str, str], asyncio.Lock] = {}

    async def shutdown(self) -> None:
        for client in self._pooled_clients.values():
            await client.aclose()
        self._pooled_clients.clear()

    def _get_lock(self, key: tuple[str, str, str]) -> asyncio.Lock:
        if key not in self._auth_locks:
            self._auth_locks[key] = asyncio.Lock()
        return self._auth_locks[key]

    def _get_client(self, verify_tls: bool) -> httpx.AsyncClient:
        if self._injected_client is not None:
            return self._injected_client
        if verify_tls not in self._pooled_clients:
            self._pooled_clients[verify_tls] = httpx.AsyncClient(
                verify=verify_tls,
                timeout=12.0,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            )
        return self._pooled_clients[verify_tls]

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
        data = _safe_json(resp, endpoint=endpoint)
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
        cache_key = (base_url.rstrip("/"), omadac_id, client_id)
        self._token_cache[cache_key] = str(token)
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
        cache_key = (base_url.rstrip("/"), omadac_id, client_id)
        lock = self._get_lock(cache_key)
        if not api_key and cache_key not in self._token_cache:
            async with lock:
                if cache_key not in self._token_cache:
                    await self._authenticate(
                        client,
                        base_url=base_url,
                        omadac_id=omadac_id,
                        client_id=client_id,
                        client_secret=client_secret,
                    )

        for attempt in range(2):
            used_token = api_key if api_key else self._token_cache[cache_key]
            headers = {"Authorization": f"AccessToken={used_token}"}
            if api_version:
                headers["api-version"] = api_version
            url = f"{base_url.rstrip('/')}{path}"
            resp = await client.request(method, url, headers=headers, params=params)
            data = _safe_json(resp, endpoint=path)
            error_code = data.get("errorCode", 0)

            if (
                not api_key
                and (resp.status_code == 401 or error_code == OMADA_TOKEN_EXPIRED_CODE)
                and attempt == 0
            ):
                async with lock:
                    # Double-check: only re-authenticate if another coroutine hasn't refreshed it
                    if self._token_cache.get(cache_key) == used_token:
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
        cache_key = (base_url.rstrip("/"), omadac_id, site_name.lower())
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

    async def test_connection(self, device: DeviceSpec) -> ConnectionTestResult:
        o = self._extract_opts(device)
        if not self._has_credentials(o):
            return ConnectionTestResult(
                ok=False,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary="Omada Open API credentials not configured.",
            )
        try:
            diag = await self.diagnose_connection(
                base_url=o["base_url"],
                omadac_id=o["omadac_id"],
                client_id=o["client_id"],
                client_secret=o["client_secret"],
                api_key=o["api_key"],
                site_id=o["site_id"],
                site_name=o["site_name"],
                verify_tls=o["verify_tls"],
            )
            return ConnectionTestResult(
                ok=True,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary=f"Connected to Omada site {diag['resolved_site_id']} ({diag['device_count']} devices, {diag['client_count']} clients).",
                details=diag,
            )
        except (OmadaApiError, httpx.HTTPError) as exc:
            return ConnectionTestResult(
                ok=False,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary=redact_text(str(exc)),
            )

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
        client = self._get_client(verify_tls)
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
                {"siteId": s.get("siteId") or s.get("id"), "name": s.get("name")} for s in sites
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
                    CapabilityKey.CONTROLLER_OPEN_API: CapabilitySupport(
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

        client = self._get_client(o["verify_tls"])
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
                CapabilityKey.CONTROLLER_OPEN_API: CapabilitySupport(
                    level="full", assurance=AssuranceLevel.VERIFIED
                ),
                CapabilityKey.WLAN_SSID_CRUD: CapabilitySupport(
                    level="full", assurance=AssuranceLevel.VERIFIED
                ),
                CapabilityKey.VLAN_LAN_CRUD: CapabilitySupport(
                    level="full", assurance=AssuranceLevel.VERIFIED
                ),
                CapabilityKey.OBSERVABILITY_CLIENTS: CapabilitySupport(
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
            safe_err = redact_text(str(exc))
            ctrl_profile = CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                quality_tier=self.manifest.quality_tier,
                management_scope=self.manifest.management_scope,
                transport_class=self.manifest.transport_class,
                operating_mode="open_api_error",
                warnings=[*warnings, safe_err],
                capabilities={
                    CapabilityKey.CONTROLLER_OPEN_API: CapabilitySupport(
                        level="none",
                        assurance=AssuranceLevel.VERIFIED,
                        note=safe_err,
                    ),
                    **device.capability_overrides,
                },
            )
            return [ctrl_profile] + [
                self._child_profile(child, verified=False) for child in children
            ]

    def _child_profile(self, child: DeviceSpec, *, verified: bool) -> CapabilityProfile:
        assurance = AssuranceLevel.VERIFIED if verified else AssuranceLevel.BEST_EFFORT
        caps: dict[str, CapabilitySupport] = {}
        if child.role in (DeviceRole.CORE_SWITCH, DeviceRole.EDGE_SWITCH):
            caps[CapabilityKey.VLAN_8021Q] = CapabilitySupport(level="full", assurance=assurance)
            caps[CapabilityKey.POE_CONTROL] = CapabilitySupport(
                level="partial",
                assurance=assurance,
                note="Requires Site Device Manager Modify + Profile Overrides on some JetStream models",
            )
        elif child.role == DeviceRole.ACCESS_POINT:
            caps[CapabilityKey.WLAN_MULTI_SSID] = CapabilitySupport(level="full", assurance=assurance)
            caps[CapabilityKey.WLAN_VLAN_TAGGING] = CapabilitySupport(
                level="full", assurance=assurance
            )
        elif child.role == DeviceRole.GATEWAY:
            caps[CapabilityKey.ROUTING_VLANS] = CapabilitySupport(level="full", assurance=assurance)
            caps[CapabilityKey.DHCP_SERVER] = CapabilitySupport(level="full", assurance=assurance)
            caps[CapabilityKey.QOS_UPLOAD_SHAPING] = CapabilitySupport(
                level="partial", assurance=assurance
            )
            caps[CapabilityKey.WAN_MULTI_WAN_FAILOVER] = CapabilitySupport(
                level="full", assurance=assurance
            )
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
        issues: list[PluginIssue] = []

        if "OC200" in (device.identity.hardware.model or "").upper():
            issues.append(
                PluginIssue(
                    issue_id=f"omada:oc200:{device.identity.role_id}",
                    role_id=device.identity.role_id,
                    plugin_id=self.manifest.plugin_id,
                    severity="warning",
                    category="hardware_limitation",
                    title="OC200 Open API restriction",
                    summary="OC200 firmware v5.15+ strips or restricts Open API endpoints.",
                    remediation="Use Omada Software Controller, OC300, or Cloud-Based Controller.",
                    auto_clear_on_success=False,
                )
            )

        if not self._has_credentials(o):
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="unknown",
                        assurance=AssuranceLevel.BEST_EFFORT,
                        error="Omada Open API credentials not configured",
                    )
                ],
                issues=issues,
            )

        client = self._get_client(o["verify_tls"])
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
                            source_role_id=device.identity.role_id,
                        )
                    )
            except (OmadaApiError, httpx.HTTPError) as exc:
                issues.append(
                    PluginIssue(
                        issue_id=f"omada:clients:{device.identity.role_id}",
                        role_id=device.identity.role_id,
                        plugin_id=self.manifest.plugin_id,
                        severity="warning",
                        category="partial_poll_failure",
                        title="Omada client list unavailable",
                        summary=redact_text(str(exc)),
                        remediation="Verify Open API role permissions for site client reads.",
                    )
                )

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
                cpu_val = matched.get("cpuUtil")
                mem_val = matched.get("memUtil")

                sys_obs = SystemObservation(
                    cpu_pct=float(cpu_val) if isinstance(cpu_val, (int, float)) else None,
                    memory_pct=float(mem_val) if isinstance(mem_val, (int, float)) else None,
                    firmware_version=str(matched.get("firmwareVersion"))
                    if matched.get("firmwareVersion")
                    else None,
                    model=str(matched.get("model")) if matched.get("model") else None,
                    observed_ip=str(matched.get("ip")) if matched.get("ip") else None,
                    uptime_display=str(uptime_raw) if uptime_raw is not None else None,
                )
                uplink_obs = (
                    UplinkObservation(
                        parent_name=str(matched.get("uplinkDeviceName"))
                        if matched.get("uplinkDeviceName")
                        else None,
                        parent_mac=str(matched.get("uplinkDeviceMac")).upper().replace("-", ":")
                        if matched.get("uplinkDeviceMac")
                        else None,
                        parent_port=str(matched.get("uplinkDevicePort"))
                        if matched.get("uplinkDevicePort") is not None
                        else None,
                        link_speed_mbps=link_speed_mbps,
                    )
                    if (matched.get("uplinkDeviceName") or link_speed_mbps is not None)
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
                        system=sys_obs,
                        uplink=uplink_obs,
                        metrics={
                            "firmware": sys_obs.firmware_version,
                            "model": sys_obs.model,
                            "ip": sys_obs.observed_ip,
                            "uptime_display": sys_obs.uptime_display,
                            "cpu_util": cpu_val,
                            "mem_util": mem_val,
                            "uplink_device_name": uplink_obs.parent_name if uplink_obs else None,
                            "uplink_device_mac": uplink_obs.parent_mac if uplink_obs else None,
                            "uplink_device_port": uplink_obs.parent_port if uplink_obs else None,
                            "link_speed_mbps": link_speed_mbps,
                            "switch_consistent": matched.get("switchConsistent"),
                        },
                    )
                )

            # Fetch configured WLAN groups & SSIDs (including Guest Network isolation posture)
            observed_ssids: list[ObservedSsid] = []
            ap_role_ids = [
                ch.identity.role_id for ch in children if ch.role == DeviceRole.ACCESS_POINT
            ]
            try:
                wlans_resp = await self._request(
                    client,
                    method="GET",
                    base_url=o["base_url"],
                    omadac_id=o["omadac_id"],
                    client_id=o["client_id"],
                    client_secret=o["client_secret"],
                    api_key=o["api_key"],
                    path=f"/openapi/v1/{o['omadac_id']}/sites/{site_id}/wireless-network/wlans",
                )
                w_res = wlans_resp.get("result")
                wlan_groups = (
                    w_res
                    if isinstance(w_res, list)
                    else (w_res.get("data", []) if isinstance(w_res, dict) else [])
                )
                for wg in wlan_groups:
                    wid = wg.get("wlanId") or wg.get("id")
                    if not wid:
                        continue
                    raw_ssids = await self._paginated_get(
                        client,
                        base_url=o["base_url"],
                        omadac_id=o["omadac_id"],
                        client_id=o["client_id"],
                        client_secret=o["client_secret"],
                        api_key=o["api_key"],
                        path=f"/openapi/v1/{o['omadac_id']}/sites/{site_id}/wireless-network/wlans/{wid}/ssids",
                        page_size=50,
                        max_pages=4,
                    )
                    for item in raw_ssids:
                        s_name = str(item.get("name", "")).strip()
                        if not s_name:
                            continue
                        guest = bool(item.get("guestNetEnable", False))
                        vlan_id: int | None = None
                        if item.get("vlanEnable"):
                            raw_vid = item.get("vlanId")
                            if raw_vid is None and isinstance(item.get("vlanSetting"), dict):
                                raw_vid = item["vlanSetting"].get("customConfig", {}).get("vlanId")
                            if isinstance(raw_vid, int):
                                vlan_id = raw_vid
                        sec_code = item.get("security")
                        sec_label = (
                            _OMADA_SECURITY_MAP.get(sec_code)
                            if isinstance(sec_code, int)
                            else None
                        )
                        observed_ssids.append(
                            ObservedSsid(
                                ssid=s_name,
                                provider_plugin=self.manifest.plugin_id,
                                source_role_id=device.identity.role_id,
                                broadcast_role_ids=ap_role_ids,
                                bands=_decode_omada_bands(item.get("band")),
                                vlan_id=vlan_id,
                                guest_isolated=guest,
                                local_access="guest_isolated" if guest else "full_lan",
                                internet_access="allowed",
                                security=sec_label,
                                hidden=not bool(item.get("broadcast", True)),
                                enabled=bool(item.get("wlanEnable", True)),
                            )
                        )
            except (OmadaApiError, httpx.HTTPError):
                # Optional endpoint; older controllers/roles may not expose WLAN list
                pass

            return ObservationBatch(
                observations=observations,
                clients=normalized_clients,
                ssids=observed_ssids,
                issues=issues,
            )
        except OmadaApiError as exc:
            safe_msg = redact_text(str(exc))
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=device.identity.role_id,
                        status="degraded",
                        assurance=AssuranceLevel.VERIFIED,
                        error=safe_msg,
                    )
                ],
                issues=issues,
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
                        error=redact_text(f"Omada HTTP transport error: {exc}"),
                    )
                ],
                issues=issues,
            )


def create_plugin() -> OmadaOpenApiPlugin:
    return OmadaOpenApiPlugin()
