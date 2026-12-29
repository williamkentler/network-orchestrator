"""OpenWrt plugin (Gold Tier) using native ``ubus`` JSON-RPC over HTTP/HTTPS.

Implements:
- ``CapabilityProber``: probes ``system.board``, wireless radios, ``sqm`` QoS, and ``mwan3`` failover.
- ``StateObserver``: collects uptime, CPU load, memory, WAN status, and merges DHCP leases +
  ``hostapd`` / ``iwinfo`` wireless associations into ``ObservationBatch.clients``.
- ``IntentPlanner``: compiles dry-run ``ChangePlan`` diffs for scoped WLAN SSID intent with
  OpenWrt's native timed ``uci confirm`` atomic rollback metadata (read-only safe).

Design properties:
- Pooled ``httpx.AsyncClient`` closed cleanly in ``shutdown()``.
- Session token cache keyed by ``(base_url, username)`` with double-checked refresh on ``-32002``.
- Zero external dependencies beyond ``httpx`` and ``pydantic``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ..models import (
    AssuranceLevel,
    CapabilityKey,
    CapabilityProfile,
    CapabilitySupport,
    DeviceObservation,
    DeviceSpec,
    DriverQualityTier,
    ManagementScope,
    PluginIssue,
    SystemObservation,
    TransportClass,
    normalize_mac,
)
from ..redaction import redact_data, redact_text
from .contracts import (
    BasePlugin,
    ChangePlan,
    ConnectionTestResult,
    ObservationBatch,
    ObservedClient,
    ObservedSsid,
    PluginManifest,
    ResourceDiff,
)

logger = logging.getLogger(__name__)

_UBUS_ACCESS_DENIED = -32002
_UBUS_ZERO_SESSION = "00000000000000000000000000000000"


class OpenWrtPluginConfig(BaseModel):
    """Typed driver.options schema for an OpenWrt router or AP."""

    base_url: str = Field(
        default="",
        description="OpenWrt ubus HTTP/HTTPS base URL (e.g. https://10.10.0.1). Defaults to http://<management_ip>.",
    )
    username: str = Field(default="netorch", description="OpenWrt rpcd/ubus username")
    password: str = Field(default="", description="OpenWrt rpcd/ubus password (via ${ENV_VAR})")
    verify_tls: bool = Field(default=False, description="Verify TLS certificate for HTTPS ubus")
    timeout_seconds: float = Field(default=8.0, ge=1.0, le=30.0)


def parse_dnsmasq_leases(raw: str) -> dict[str, tuple[str | None, str | None]]:
    """Parse ``/tmp/dhcp.leases`` lines: ``<expiry> <mac> <ip> <hostname> <client_id>``."""
    out: dict[str, tuple[str | None, str | None]] = {}
    for line in raw.splitlines():
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        mac = normalize_mac(parts[1])
        if not mac:
            continue
        ip = parts[2] if parts[2] != "*" else None
        host = parts[3] if parts[3] != "*" else None
        out[mac] = (ip, host)
    return out


class OpenWrtPlugin(BasePlugin):
    """Gold-tier OpenWrt plugin over native ``/ubus`` JSON-RPC."""

    manifest = PluginManifest(
        plugin_id="openwrt",
        display_name="OpenWrt (ubus JSON-RPC)",
        version="0.1.0",
        description="Native OpenWrt ubus RPC monitoring, capability probing, client discovery, and atomic-rollback dry-run planning.",
        quality_tier=DriverQualityTier.GOLD,
        management_scope=ManagementScope.STANDALONE_DEVICE,
        transport_class=TransportClass.LOCAL_RPC,
        supports_atomic_rollback=True,
        supports_burst_mode=True,
        default_poll_interval_seconds=30,
        min_poll_interval_seconds=5,
        default_timeout_seconds=12.0,
        max_concurrency=4,
        config_schema=OpenWrtPluginConfig.model_json_schema(),
    )

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._custom_transport = transport
        self._clients: dict[bool, httpx.AsyncClient] = {}
        self._sessions: dict[tuple[str, str], str] = {}
        self._auth_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._rpc_id: int = 0

    def _get_client(self, *, verify_tls: bool) -> httpx.AsyncClient:
        key = bool(verify_tls)
        client = self._clients.get(key)
        if client is None or client.is_closed:
            client = httpx.AsyncClient(
                verify=key,
                transport=self._custom_transport,
                limits=httpx.Limits(max_connections=12, max_keepalive_connections=6),
            )
            self._clients[key] = client
        return client

    async def shutdown(self) -> None:
        for client in self._clients.values():
            if not client.is_closed:
                await client.aclose()
        self._clients.clear()
        self._sessions.clear()

    def _lock_for(self, cache_key: tuple[str, str]) -> asyncio.Lock:
        if cache_key not in self._auth_locks:
            self._auth_locks[cache_key] = asyncio.Lock()
        return self._auth_locks[cache_key]

    @staticmethod
    def _parse_config(device: DeviceSpec) -> OpenWrtPluginConfig:
        opts = dict(device.driver.options)
        if not opts.get("base_url") and device.management_ip:
            opts["base_url"] = f"http://{device.management_ip}"
        return OpenWrtPluginConfig.model_validate(opts)

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    @staticmethod
    def _safe_json(resp: httpx.Response) -> dict[str, Any]:
        try:
            data = resp.json()
        except ValueError:
            return {
                "error": {
                    "code": -32700,
                    "message": f"Non-JSON response (HTTP {resp.status_code})",
                    "raw_excerpt": redact_text(resp.text[:400]),
                }
            }
        return data if isinstance(data, dict) else {"result": data}

    async def _ubus_raw(
        self,
        cfg: OpenWrtPluginConfig,
        session_id: str,
        method: str,
        params: list[Any],
    ) -> tuple[int, dict[str, Any]]:
        url = f"{cfg.base_url.rstrip('/')}/ubus"
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
            "params": [session_id, *params],
        }
        client = self._get_client(verify_tls=cfg.verify_tls)
        resp = await client.post(url, json=payload, timeout=cfg.timeout_seconds)
        return resp.status_code, self._safe_json(resp)

    async def _authenticate(
        self, cfg: OpenWrtPluginConfig, *, force_refresh: bool = False
    ) -> tuple[str | None, int | None, dict[str, Any] | None]:
        cache_key = (cfg.base_url.rstrip("/"), cfg.username)
        if not force_refresh and cache_key in self._sessions:
            return self._sessions[cache_key], None, None

        async with self._lock_for(cache_key):
            if not force_refresh and cache_key in self._sessions:
                return self._sessions[cache_key], None, None

            status, body = await self._ubus_raw(
                cfg,
                _UBUS_ZERO_SESSION,
                "call",
                [
                    "session",
                    "login",
                    {"username": cfg.username, "password": cfg.password, "timeout": 300},
                ],
            )
            result = body.get("result")
            if (
                status == 200
                and isinstance(result, list)
                and len(result) >= 2
                and result[0] == 0
                and isinstance(result[1], dict)
                and result[1].get("ubus_rpc_session")
            ):
                token = str(result[1]["ubus_rpc_session"])
                self._sessions[cache_key] = token
                return token, status, None
            return None, status, redact_data(body)

    async def _ubus_call(
        self,
        cfg: OpenWrtPluginConfig,
        obj: str,
        method: str,
        args: dict[str, Any] | None = None,
    ) -> tuple[bool, int | None, dict[str, Any]]:
        """Invoke ``ubus call <obj> <method> <args>`` with automatic session refresh."""
        token, status, err_body = await self._authenticate(cfg)
        if not token:
            return False, status, err_body or {"error": "Authentication failed"}

        for attempt in range(2):
            http_status, body = await self._ubus_raw(cfg, token, "call", [obj, method, args or {}])
            err = body.get("error")
            if (
                attempt == 0
                and (
                    http_status in (401, 403)
                    or (isinstance(err, dict) and err.get("code") == _UBUS_ACCESS_DENIED)
                )
            ):
                token, status, err_body = await self._authenticate(cfg, force_refresh=True)
                if not token:
                    return False, status, err_body or {"error": "Session refresh failed"}
                continue

            if http_status != 200 or err:
                return False, http_status, redact_data(body)

            res = body.get("result")
            if isinstance(res, list) and len(res) >= 1:
                rc = res[0]
                data = res[1] if len(res) >= 2 and isinstance(res[1], dict) else {}
                if rc == 0:
                    return True, http_status, data
                return False, http_status, {"ubus_rc": rc, "detail": redact_data(data)}
            return False, http_status, redact_data(body)

        return False, None, {"error": "Exhausted ubus retry attempts"}

    async def _ubus_list(self, cfg: OpenWrtPluginConfig) -> set[str]:
        token, _, _ = await self._authenticate(cfg)
        if not token:
            return set()
        http_status, body = await self._ubus_raw(cfg, token, "list", [])
        if http_status == 200 and isinstance(body.get("result"), dict):
            return set(body["result"].keys())
        return set()

    async def probe_capabilities(
        self,
        device: DeviceSpec,
        managed_children: list[DeviceSpec],
    ) -> list[CapabilityProfile]:
        cfg = self._parse_config(device)
        base_caps: dict[str, CapabilitySupport] = {
            CapabilityKey.ROUTING_VLANS: CapabilitySupport(
                level="full", assurance=AssuranceLevel.INFERRED, note="OpenWrt DSA/802.1Q VLAN routing"
            ),
            CapabilityKey.VLAN_8021Q: CapabilitySupport(
                level="full", assurance=AssuranceLevel.INFERRED
            ),
            CapabilityKey.DHCP_SERVER: CapabilitySupport(
                level="full", assurance=AssuranceLevel.INFERRED, note="OpenWrt dnsmasq/odhcpd via UCI"
            ),
            CapabilityKey.WLAN_MULTI_SSID: CapabilitySupport(
                level="unknown", assurance=AssuranceLevel.INFERRED
            ),
            CapabilityKey.QOS_UPLOAD_SHAPING: CapabilitySupport(
                level="unknown", assurance=AssuranceLevel.INFERRED
            ),
            CapabilityKey.WAN_MULTI_WAN_FAILOVER: CapabilitySupport(
                level="unknown", assurance=AssuranceLevel.INFERRED
            ),
            CapabilityKey.OBSERVABILITY_CLIENTS: CapabilitySupport(
                level="full", assurance=AssuranceLevel.INFERRED
            ),
            CapabilityKey.WLAN_SSID_CRUD: CapabilitySupport(
                level="full",
                assurance=AssuranceLevel.INFERRED,
                note="OpenWrt UCI wireless CRUD with timed atomic rollback",
            ),
        }

        if cfg.base_url and cfg.password:
            try:
                ok_board, _, board = await self._ubus_call(cfg, "system", "board")
                if ok_board:
                    model = board.get("model") or board.get("board_name") or "OpenWrt"
                    release = (board.get("release") or {}).get("version", "")
                    base_caps[CapabilityKey.ROUTING_VLANS] = CapabilitySupport(
                        level="full",
                        assurance=AssuranceLevel.VERIFIED,
                        note=f"{model} ({release})".strip(),
                    )
                    base_caps[CapabilityKey.VLAN_8021Q] = CapabilitySupport(
                        level="full", assurance=AssuranceLevel.VERIFIED
                    )
                    base_caps[CapabilityKey.DHCP_SERVER] = CapabilitySupport(
                        level="full", assurance=AssuranceLevel.VERIFIED
                    )
                    base_caps[CapabilityKey.OBSERVABILITY_CLIENTS] = CapabilitySupport(
                        level="full", assurance=AssuranceLevel.VERIFIED
                    )

                    # Detect wireless radios via iwinfo or hostapd.* ubus objects
                    ubus_objs = await self._ubus_list(cfg)
                    hostapd_ifaces = [o for o in ubus_objs if o.startswith("hostapd.")]
                    ok_iw, _, iw_data = await self._ubus_call(cfg, "iwinfo", "devices")
                    iw_devs = iw_data.get("devices", []) if ok_iw else []
                    has_wifi = bool(hostapd_ifaces or iw_devs)
                    base_caps[CapabilityKey.WLAN_MULTI_SSID] = CapabilitySupport(
                        level="full" if has_wifi else "none",
                        assurance=AssuranceLevel.VERIFIED,
                        note=(
                            f"{len(hostapd_ifaces or iw_devs)} wireless interface(s) detected"
                            if has_wifi
                            else "No wireless radios detected on this OpenWrt device"
                        ),
                    )
                    base_caps[CapabilityKey.WLAN_SSID_CRUD] = CapabilitySupport(
                        level="full" if has_wifi else "none",
                        assurance=AssuranceLevel.VERIFIED,
                        note="OpenWrt UCI wireless CRUD with timed uci.confirm atomic rollback"
                        if has_wifi
                        else "No wireless radios detected",
                    )

                    # Detect SQM CAKE upload shaping package via UCI
                    ok_sqm, _, sqm_cfg = await self._ubus_call(
                        cfg, "uci", "get", {"config": "sqm"}
                    )
                    has_sqm = ok_sqm and bool(sqm_cfg.get("values"))
                    base_caps[CapabilityKey.QOS_UPLOAD_SHAPING] = CapabilitySupport(
                        level="full" if has_sqm else "partial",
                        assurance=AssuranceLevel.VERIFIED,
                        note=(
                            "SQM (CAKE/fq_codel) configured via UCI"
                            if has_sqm
                            else "OpenWrt supports SQM/CAKE; install luci-app-sqm to enable upload shaping"
                        ),
                    )

                    # Detect mwan3 multi-WAN failover
                    ok_mwan, _, mwan_cfg = await self._ubus_call(
                        cfg, "uci", "get", {"config": "mwan3"}
                    )
                    has_mwan = ok_mwan and bool(mwan_cfg.get("values"))
                    base_caps[CapabilityKey.WAN_MULTI_WAN_FAILOVER] = CapabilitySupport(
                        level="full" if has_mwan else "none",
                        assurance=AssuranceLevel.VERIFIED,
                        note=(
                            "mwan3 multi-WAN failover active"
                            if has_mwan
                            else "mwan3 package not configured"
                        ),
                    )
            except httpx.HTTPError as exc:
                logger.warning("OpenWrt capability probe unreachable for %s: %s", device.identity.role_id, exc)

        base_caps.update(device.capability_overrides)
        return [
            CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                management_scope=self.manifest.management_scope,
                operating_mode=device.operating_mode,
                atomic_rollback=True,
                capabilities=base_caps,
            )
        ]

    async def observe(
        self,
        device: DeviceSpec,
        managed_children: list[DeviceSpec],
    ) -> ObservationBatch:
        cfg = self._parse_config(device)
        rid = device.identity.role_id

        if not cfg.base_url or not cfg.password:
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=rid,
                        status="unknown",
                        assurance=AssuranceLevel.INFERRED,
                        error="OpenWrt credentials not configured (set base_url/management_ip and password)",
                    )
                ],
                issues=[
                    PluginIssue(
                        issue_id=f"openwrt-config:{rid}",
                        role_id=rid,
                        plugin_id=self.manifest.plugin_id,
                        severity="warning",
                        category="config_error",
                        title=f"OpenWrt ubus credentials missing for {device.identity.display_name}",
                        summary="OpenWrt plugin requires a configured ubus username and password.",
                        remediation="Add an rpcd user with read ACLs and set its password via ${ENV_VAR} in topology.yaml.",
                    )
                ],
            )

        try:
            ok_info, http_status, info = await self._ubus_call(cfg, "system", "info")
            if not ok_info:
                is_auth = http_status in (401, 403) or (
                    isinstance(info.get("error"), dict)
                    and info["error"].get("code") == _UBUS_ACCESS_DENIED
                )
                return ObservationBatch(
                    observations=[
                        DeviceObservation(
                            role_id=rid,
                            status="degraded",
                            assurance=AssuranceLevel.INFERRED,
                            error=f"OpenWrt ubus call failed (HTTP {http_status})",
                        )
                    ],
                    issues=[
                        PluginIssue(
                            issue_id=f"openwrt-auth:{rid}",
                            role_id=rid,
                            plugin_id=self.manifest.plugin_id,
                            severity="critical" if is_auth else "warning",
                            category="auth_error" if is_auth else "driver_error",
                            title=f"OpenWrt ubus {'authentication/ACL' if is_auth else 'RPC'} error on {device.identity.display_name}",
                            summary=redact_text(str(info)),
                            remediation="Verify ubus credentials and /usr/share/rpcd/acl.d/netorch.json read grants.",
                        )
                    ],
                    raw_error_payload=info,
                    error_endpoint=f"{cfg.base_url.rstrip('/')}/ubus (system.info)",
                    error_http_status=http_status,
                )

            ok_board, _, board = await self._ubus_call(cfg, "system", "board")
            firmware = None
            model = None
            if ok_board:
                rel = board.get("release") or {}
                firmware = rel.get("description") or rel.get("version")
                model = board.get("model") or board.get("board_name")

            uptime = info.get("uptime")
            uptime_int = int(uptime) if isinstance(uptime, (int, float)) else None

            mem = info.get("memory") or {}
            mem_total = mem.get("total")
            mem_avail = mem.get("available", mem.get("free"))
            mem_pct: float | None = None
            if isinstance(mem_total, (int, float)) and mem_total > 0 and isinstance(mem_avail, (int, float)):
                mem_pct = round(((mem_total - mem_avail) / mem_total) * 100.0, 1)

            load = info.get("load")
            load_1m = round(float(load[0]) / 65536.0, 2) if isinstance(load, list) and load else None
            cpu_pct = round(min(100.0, load_1m * 100.0), 1) if load_1m is not None else None

            # Collect DHCP leases + wireless hostapd associations
            clients_by_mac: dict[str, ObservedClient] = {}

            ok_leases, _, leases_resp = await self._ubus_call(
                cfg, "luci-rpc", "getDHCPLeases", {}
            )
            if ok_leases and isinstance(leases_resp.get("dhcp_leases"), list):
                for lease in leases_resp["dhcp_leases"]:
                    mac = normalize_mac(str(lease.get("macaddr", "")))
                    if not mac:
                        continue
                    clients_by_mac[mac] = ObservedClient(
                        mac_address=mac,
                        ip_address=lease.get("ipaddr"),
                        name=lease.get("hostname") or None,
                        wireless=False,
                        source_plugin=self.manifest.plugin_id,
                        source_role_id=rid,
                    )
            else:
                ok_file, _, file_resp = await self._ubus_call(
                    cfg, "file", "read", {"path": "/tmp/dhcp.leases"}
                )
                if ok_file and isinstance(file_resp.get("data"), str):
                    for mac, (ip, host) in parse_dnsmasq_leases(file_resp["data"]).items():
                        clients_by_mac[mac] = ObservedClient(
                            mac_address=mac,
                            ip_address=ip,
                            name=host,
                            wireless=False,
                            source_plugin=self.manifest.plugin_id,
                            source_role_id=rid,
                        )

            ubus_objs = await self._ubus_list(cfg)
            ssids_by_name: dict[str, set[str]] = {}
            for obj in sorted(o for o in ubus_objs if o.startswith("hostapd.")):
                iface = obj.split(".", 1)[1]
                ok_st, _, st = await self._ubus_call(cfg, obj, "get_status")
                ssid = st.get("ssid") if ok_st else None
                if ssid:
                    freq = st.get("freq")
                    band = (
                        "6GHz"
                        if isinstance(freq, int) and freq >= 5925
                        else "5GHz"
                        if isinstance(freq, int) and freq >= 5000
                        else "2.4GHz"
                    )
                    ssids_by_name.setdefault(str(ssid), set()).add(band)
                ok_cl, _, cl = await self._ubus_call(cfg, obj, "get_clients")
                if not ok_cl or not isinstance(cl.get("clients"), dict):
                    continue
                for raw_mac, cinfo in cl["clients"].items():
                    mac = normalize_mac(str(raw_mac))
                    if not mac or not isinstance(cinfo, dict):
                        continue
                    sig = cinfo.get("signal")
                    sig_int = int(sig) if isinstance(sig, (int, float)) else None
                    existing = clients_by_mac.get(mac)
                    if existing:
                        clients_by_mac[mac] = existing.model_copy(
                            update={
                                "wireless": True,
                                "ssid": ssid or existing.ssid,
                                "ap_name": device.identity.display_name,
                                "signal_level": sig_int,
                            }
                        )
                    else:
                        clients_by_mac[mac] = ObservedClient(
                            mac_address=mac,
                            wireless=True,
                            ssid=ssid,
                            ap_name=device.identity.display_name,
                            signal_level=sig_int,
                            source_plugin=self.manifest.plugin_id,
                            source_role_id=rid,
                        )
                    _ = iface  # retained for clarity

            # Collect WAN interface IP/status if available
            wan_ip: str | None = None
            wan_up: bool | None = None
            ok_wan, _, wan_data = await self._ubus_call(cfg, "network.interface.wan", "status")
            if ok_wan:
                wan_up = bool(wan_data.get("up"))
                addrs = wan_data.get("ipv4-address") or []
                if isinstance(addrs, list) and addrs and isinstance(addrs[0], dict):
                    wan_ip = addrs[0].get("address")

            clients = list(clients_by_mac.values())
            obs = DeviceObservation(
                role_id=rid,
                status="up",
                assurance=AssuranceLevel.VERIFIED,
                uptime_seconds=uptime_int,
                client_count=len(clients),
                system=SystemObservation(
                    cpu_pct=cpu_pct,
                    memory_pct=mem_pct,
                    load_1m=load_1m,
                    firmware_version=str(firmware) if firmware else None,
                ),
                metrics={
                    k: v
                    for k, v in {
                        "model": model,
                        "cpu_util": cpu_pct,
                        "mem_util": mem_pct,
                        "load_1m": load_1m,
                        "wan_up": wan_up,
                        "wan_ip": wan_ip,
                    }.items()
                    if v is not None
                },
            )
            ssids = [
                ObservedSsid(
                    ssid=s_name,
                    provider_plugin=self.manifest.plugin_id,
                    source_role_id=rid,
                    broadcast_role_ids=[rid],
                    bands=sorted(bands),
                )
                for s_name, bands in sorted(ssids_by_name.items())
            ]
            return ObservationBatch(observations=[obs], clients=clients, ssids=ssids)

        except httpx.HTTPError as exc:
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=rid,
                        status="down",
                        assurance=AssuranceLevel.VERIFIED,
                        error=redact_text(f"OpenWrt ubus unreachable: {exc}"),
                    )
                ]
            )

    async def test_connection(self, device: DeviceSpec) -> ConnectionTestResult:
        cfg = self._parse_config(device)
        if not cfg.base_url or not cfg.password:
            return ConnectionTestResult(
                ok=False,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary="Missing OpenWrt base_url/management_ip or password.",
            )
        try:
            ok_board, status, board = await self._ubus_call(cfg, "system", "board")
            if not ok_board:
                return ConnectionTestResult(
                    ok=False,
                    plugin_id=self.manifest.plugin_id,
                    role_id=device.identity.role_id,
                    summary=f"OpenWrt ubus login/board probe failed (HTTP {status}).",
                    details={"error": redact_data(board)},
                )
            rel = board.get("release") or {}
            return ConnectionTestResult(
                ok=True,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary=(
                    f"Connected to {board.get('model') or board.get('board_name', 'OpenWrt')} "
                    f"({rel.get('description') or rel.get('version', 'unknown')})"
                ),
                details=redact_data(
                    {
                        "hostname": board.get("hostname"),
                        "model": board.get("model"),
                        "kernel": board.get("kernel"),
                        "release": rel.get("version"),
                    }
                ),
            )
        except httpx.HTTPError as exc:
            return ConnectionTestResult(
                ok=False,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary=redact_text(f"Connection failed: {exc}"),
            )

    async def plan_intent(
        self,
        device: DeviceSpec,
        *,
        domain: str,
        desired_state: dict[str, Any],
    ) -> ChangePlan:
        """Compile a dry-run ChangePlan for scoped OpenWrt UCI intent (v0.2+ Plan/Diff contract)."""
        cfg = self._parse_config(device)
        if domain != "wlan_ssid":
            return ChangePlan(
                role_id=device.identity.role_id,
                domain=domain,
                summary=f"Domain '{domain}' is not yet automated on OpenWrt; manual steps required.",
                manual_steps=[f"Configure '{domain}' manually via LuCI or UCI on {device.identity.display_name}."],
                supports_atomic_rollback=True,
                rollback_timeout_seconds=60,
            )

        desired_ssid = str(desired_state.get("ssid", "")).strip()
        desired_enc = str(desired_state.get("encryption", "psk2"))
        desired_network = str(desired_state.get("network", "lan"))
        section = str(desired_state.get("uci_section", "default_radio0"))

        current_ssid: Any = None
        current_enc: Any = None
        current_network: Any = None
        if cfg.base_url and cfg.password:
            ok, _, cur = await self._ubus_call(
                cfg, "uci", "get", {"config": "wireless", "section": section}
            )
            if ok and isinstance(cur.get("values"), dict):
                vals = cur["values"]
                current_ssid = vals.get("ssid")
                current_enc = vals.get("encryption")
                current_network = vals.get("network")

        diffs: list[ResourceDiff] = []
        if desired_ssid and current_ssid != desired_ssid:
            diffs.append(
                ResourceDiff(
                    resource=f"wireless.{section}",
                    field="ssid",
                    before=current_ssid,
                    after=desired_ssid,
                )
            )
        if current_enc != desired_enc:
            diffs.append(
                ResourceDiff(
                    resource=f"wireless.{section}",
                    field="encryption",
                    before=current_enc,
                    after=desired_enc,
                )
            )
        if current_network != desired_network:
            diffs.append(
                ResourceDiff(
                    resource=f"wireless.{section}",
                    field="network",
                    before=current_network,
                    after=desired_network,
                )
            )

        steps = (
            [
                f"uci.set wireless.{section} (ssid/encryption/network)",
                "uci.apply with rollback=true, timeout=60s",
                "Verify management reachability and call uci.confirm before rollback timer expires",
            ]
            if diffs
            else ["No changes required; wireless section already matches desired state."]
        )
        return ChangePlan(
            role_id=device.identity.role_id,
            domain=domain,
            summary=(
                f"Update OpenWrt wireless.{section} SSID to '{desired_ssid}' ({len(diffs)} field diff(s))"
                if diffs
                else f"OpenWrt wireless.{section} already matches '{desired_ssid}'"
            ),
            diffs=diffs,
            automated_steps=steps,
            disrupts_connectivity=bool(diffs),
            lockout_risk=False,
            supports_atomic_rollback=True,
            rollback_timeout_seconds=60,
        )


def create_plugin() -> OpenWrtPlugin:
    return OpenWrtPlugin()
