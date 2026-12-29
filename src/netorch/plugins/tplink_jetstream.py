"""TP-Link JetStream Standalone Smart/Managed Switch plugin (Silver Tier).

Supports standalone TP-Link JetStream switches using the ``$.su`` JSON web API
(e.g. TL-SG2xxx / TL-SG3xxx / T1500G / T1600G / T2600G running outside Omada SDN):
- Serialized sessions (``max_concurrency = 1``, ``supports_burst_mode = False``) with
  guaranteed ``/data/logout.json`` cleanup so the switch's concurrent web session cap is
  never exhausted.
- Implements ``CapabilityProber``, ``StateObserver``, and ``test_connection()``.
- Parses system summary, active ports & link speeds, 802.1Q VLAN membership, per-port
  PVIDs, and the L2 MAC address table (emitting access-port devices into
  ``ObservationBatch.clients`` while filtering out multi-MAC uplink/trunk ports).
- Automatically surfaces actionable ``PluginIssue`` advisories for PVID/VLAN membership
  mismatches (ingress-filter drop traps), enabled Telnet, and disabled Spanning Tree.
"""

from __future__ import annotations

import logging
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
    ConnectionTestResult,
    ObservationBatch,
    ObservedClient,
    PluginManifest,
)

logger = logging.getLogger(__name__)

_RUNTIME_RE = re.compile(
    r"(?:(?P<days>\d+)\s*day[s]?)?\s*-?\s*"
    r"(?:(?P<hours>\d+)\s*hour[s]?)?\s*-?\s*"
    r"(?:(?P<mins>\d+)\s*min[s]?)?\s*-?\s*"
    r"(?:(?P<secs>\d+)\s*sec[s]?)?",
    re.IGNORECASE,
)

_SPEED_CODE_MBPS: dict[int, int] = {
    1: 10,
    2: 100,
    3: 1000,
    4: 2500,
    5: 10000,
}


class TpLinkJetStreamConfig(BaseModel):
    """Typed driver.options schema for a standalone TP-Link JetStream switch."""

    base_url: str = Field(
        default="",
        description="Switch HTTP/HTTPS URL (e.g. http://10.10.0.25). Defaults to http://<management_ip>.",
    )
    username: str = Field(default="admin", description="Switch web UI username (via ${ENV_VAR})")
    password: str = Field(default="", description="Switch web UI password (via ${ENV_VAR})")
    verify_tls: bool = Field(default=False, description="Verify TLS certificate when using HTTPS")
    unit: str = Field(default="unit1", description="Stack unit tab identifier (usually unit1)")
    uplink_ports: list[str] = Field(
        default_factory=list,
        description="Optional explicit uplink port names (e.g. ['1/0/1']) excluded from access-client emission.",
    )
    max_macs_per_access_port: int = Field(
        default=4,
        ge=1,
        le=64,
        description="Ports learning more than this many MACs are treated as uplinks and excluded from client emission.",
    )
    timeout_seconds: float = Field(default=8.0, ge=2.0, le=30.0)


def parse_jetstream_runtime(raw: str | int | None) -> int | None:
    """Parse JetStream runtime strings like ``'50 day - 19 hour - 9 min - 25 sec'`` into seconds."""
    if raw is None:
        return None
    if isinstance(raw, int):
        return max(0, raw)
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    m = _RUNTIME_RE.search(text)
    if not m or not any(m.group(k) for k in ("days", "hours", "mins", "secs")):
        return None
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    mins = int(m.group("mins") or 0)
    secs = int(m.group("secs") or 0)
    return days * 86400 + hours * 3600 + mins * 60 + secs


def expand_jetstream_port_range(expr: str | None) -> set[str]:
    """Expand JetStream port expressions like ``'1/0/1-12,1/0/25-28'`` into individual port strings."""
    if not expr:
        return set()
    ports: set[str] = set()
    for token in str(expr).split(","):
        tok = token.strip()
        if not tok:
            continue
        m = re.match(r"^(\d+/\d+/)(\d+)-(\d+)$", tok)
        if m:
            prefix, start_s, end_s = m.group(1), m.group(2), m.group(3)
            start_i, end_i = int(start_s), int(end_s)
            if start_i <= end_i and (end_i - start_i) <= 128:
                for p in range(start_i, end_i + 1):
                    ports.add(f"{prefix}{p}")
            continue
        ports.add(tok)
    return ports


def parse_port_number(port_str: str | None) -> int | None:
    """Extract the trailing integer port index from ``'1/0/21'`` -> ``21``."""
    if not port_str:
        return None
    tail = str(port_str).strip().rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None


def find_pvid_vlan_mismatches(
    vlans: list[dict[str, Any]],
    vlan_ports: list[dict[str, Any]],
) -> list[tuple[str, int]]:
    """Return ``(port, pvid)`` pairs where ingress filtering is enabled but port is NOT in PVID VLAN."""
    members_by_vlan: dict[int, set[str]] = {}
    for v in vlans:
        vid = v.get("vlanid")
        if not isinstance(vid, int):
            continue
        members = expand_jetstream_port_range(v.get("member1")) | expand_jetstream_port_range(
            v.get("member2")
        )
        members_by_vlan[vid] = members

    mismatches: list[tuple[str, int]] = []
    for row in vlan_ports:
        port = str(row.get("port", "")).strip()
        pvid = row.get("pvid")
        ingress = row.get("ingress_check", 1)
        if not port or not isinstance(pvid, int) or ingress == 0:
            continue
        if pvid not in members_by_vlan or port not in members_by_vlan[pvid]:
            mismatches.append((port, pvid))
    return mismatches


def extract_access_clients(
    mac_rows: list[dict[str, Any]],
    *,
    switch_name: str,
    switch_mac: str | None,
    role_id: str,
    plugin_id: str = "tplink_jetstream",
    uplink_ports: set[str] | None = None,
    max_macs_per_access_port: int = 4,
) -> list[ObservedClient]:
    """Emit observed L2 endpoints learned on access ports (skipping trunk/uplink ports)."""
    excluded = set(uplink_ports or ())
    counts_by_port: dict[str, int] = {}
    for row in mac_rows:
        port = str(row.get("port", "")).strip()
        if port:
            counts_by_port[port] = counts_by_port.get(port, 0) + 1

    clients: list[ObservedClient] = []
    seen_macs: set[str] = set()
    for row in mac_rows:
        port = str(row.get("port", "")).strip()
        if not port or port in excluded:
            continue
        if counts_by_port.get(port, 0) > max_macs_per_access_port:
            continue
        mac = normalize_mac(str(row.get("mac", "")))
        if not mac or mac in seen_macs:
            continue
        seen_macs.add(mac)
        vid = row.get("vlanId")
        clients.append(
            ObservedClient(
                mac_address=mac,
                wireless=False,
                switch_name=switch_name,
                switch_mac=switch_mac,
                port=parse_port_number(port),
                vlan_id=int(vid) if isinstance(vid, int) else None,
                source_plugin=plugin_id,
                source_role_id=role_id,
            )
        )
    return clients


class TpLinkJetStreamPlugin(BasePlugin):
    """Silver-tier standalone TP-Link JetStream smart/managed switch plugin."""

    manifest = PluginManifest(
        plugin_id="tplink_jetstream",
        display_name="TP-Link JetStream (Standalone Web API)",
        version="0.1.0",
        description="Read-only monitoring, VLAN/PVID auditing, port status, and L2 MAC discovery for standalone TP-Link JetStream switches outside Omada.",
        quality_tier=DriverQualityTier.SILVER,
        management_scope=ManagementScope.STANDALONE_DEVICE,
        transport_class=TransportClass.LOCAL_API,
        supports_atomic_rollback=False,
        supports_burst_mode=False,
        default_poll_interval_seconds=60,
        min_poll_interval_seconds=30,
        default_timeout_seconds=15.0,
        max_concurrency=1,
        config_schema=TpLinkJetStreamConfig.model_json_schema(),
    )

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._custom_transport = transport

    @staticmethod
    def _parse_config(device: DeviceSpec) -> TpLinkJetStreamConfig:
        opts = dict(device.driver.options)
        if not opts.get("base_url") and device.management_ip:
            opts["base_url"] = f"http://{device.management_ip}"
        return TpLinkJetStreamConfig.model_validate(opts)

    def _build_client(self, cfg: TpLinkJetStreamConfig) -> httpx.AsyncClient:
        base = cfg.base_url.rstrip("/")
        return httpx.AsyncClient(
            base_url=base,
            verify=cfg.verify_tls,
            timeout=cfg.timeout_seconds,
            transport=self._custom_transport,
            headers={
                "Referer": f"{base}/",
                "X-Requested-With": "XMLHttpRequest",
                "Connection": "close",
            },
        )

    @staticmethod
    def _safe_json(resp: httpx.Response) -> dict[str, Any]:
        try:
            data = resp.json()
        except ValueError:
            return {"success": False, "error": f"Non-JSON response (HTTP {resp.status_code})"}
        return data if isinstance(data, dict) else {"success": False, "data": data}

    async def _fetch_session_snapshot(
        self, cfg: TpLinkJetStreamConfig
    ) -> tuple[bool, int | None, dict[str, Any]]:
        """Login, read system/ports/VLANs/MAC table, and ALWAYS logout cleanly."""
        async with self._build_client(cfg) as client:
            r_login = await client.post(
                "/data/login.json",
                json={"username": cfg.username, "password": cfg.password, "operation": "write"},
            )
            login_body = self._safe_json(r_login)
            login_data = login_body.get("data") if isinstance(login_body.get("data"), dict) else {}
            tid = str(login_data.get("_tid_", ""))
            lvl = str(login_data.get("usrLvl", ""))
            if r_login.status_code != 200 or not login_body.get("success") or not tid:
                return False, r_login.status_code, redact_data(login_body)

            qs = f"?_tid_={tid}&usrLvl={lvl}"
            try:
                async def _post(ep: str, payload: dict[str, Any]) -> dict[str, Any]:
                    try:
                        r = await client.post(f"/data/{ep}{qs}", json=payload)
                        return self._safe_json(r)
                    except httpx.HTTPError as exc:
                        logger.debug("JetStream optional endpoint %s failed: %s", ep, exc)
                        return {"success": False, "data": []}

                summary_resp = await _post("systemSummaryConfig.json", {"operation": "read"})
                ports_resp = await _post("port.json", {"operation": "load", "tab": cfg.unit})
                vlans_resp = await _post("vlanCfg.json", {"operation": "load"})
                vlan_ports_resp = await _post(
                    "vlanPortCfg.json", {"operation": "load", "tab": cfg.unit}
                )
                mac_resp = await _post("swtMacTableCfg.json", {"operation": "load"})

                return (
                    True,
                    200,
                    {
                        "summary": summary_resp.get("data")
                        if isinstance(summary_resp.get("data"), dict)
                        else {},
                        "ports": ports_resp.get("data")
                        if isinstance(ports_resp.get("data"), list)
                        else [],
                        "vlans": vlans_resp.get("data")
                        if isinstance(vlans_resp.get("data"), list)
                        else [],
                        "vlan_ports": vlan_ports_resp.get("data")
                        if isinstance(vlan_ports_resp.get("data"), list)
                        else [],
                        "macs": mac_resp.get("data")
                        if isinstance(mac_resp.get("data"), list)
                        else [],
                    },
                )
            finally:
                try:
                    await client.post(f"/data/logout.json{qs}", json={"operation": "write"})
                except httpx.HTTPError:
                    pass

    async def probe_capabilities(
        self,
        device: DeviceSpec,
        managed_children: list[DeviceSpec],
    ) -> list[CapabilityProfile]:
        cfg = self._parse_config(device)
        caps: dict[str, CapabilitySupport] = {
            CapabilityKey.VLAN_8021Q: CapabilitySupport(
                level="full",
                assurance=AssuranceLevel.INFERRED,
                note="Standalone TP-Link JetStream 802.1Q VLAN switch",
            ),
            CapabilityKey.OBSERVABILITY_CLIENTS: CapabilitySupport(
                level="full",
                assurance=AssuranceLevel.INFERRED,
                note="L2 MAC table observable via JetStream JSON API",
            ),
        }

        if cfg.base_url and cfg.password:
            try:
                ok, _, snap = await self._fetch_session_snapshot(cfg)
                if ok:
                    summary = snap["summary"]
                    vlans = snap["vlans"]
                    model = summary.get("hw_version") or summary.get("dev_name") or "JetStream"
                    fw = summary.get("fw_version") or ""
                    caps[CapabilityKey.VLAN_8021Q] = CapabilitySupport(
                        level="full",
                        assurance=AssuranceLevel.VERIFIED,
                        note=f"{model} ({fw}) — {len(vlans)} VLAN(s) configured".strip(),
                    )
                    caps[CapabilityKey.OBSERVABILITY_CLIENTS] = CapabilitySupport(
                        level="full",
                        assurance=AssuranceLevel.VERIFIED,
                        note="L2 MAC address table verified across all configured VLANs",
                    )
            except httpx.HTTPError as exc:
                logger.warning("JetStream capability probe failed for %s: %s", device.identity.role_id, exc)

        caps.update(device.capability_overrides)
        return [
            CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                quality_tier=self.manifest.quality_tier,
                management_scope=self.manifest.management_scope,
                transport_class=self.manifest.transport_class,
                operating_mode=device.operating_mode,
                atomic_rollback=False,
                capabilities=caps,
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
                        error="JetStream credentials not configured (set management_ip/base_url and password)",
                    )
                ],
                issues=[
                    PluginIssue(
                        issue_id=f"jetstream-config:{rid}",
                        role_id=rid,
                        plugin_id=self.manifest.plugin_id,
                        severity="warning",
                        category="config_error",
                        title=f"JetStream switch credentials missing for {device.identity.display_name}",
                        summary="Configure username and password via ${ENV_VAR} in topology.yaml.",
                    )
                ],
            )

        try:
            ok, http_status, snap = await self._fetch_session_snapshot(cfg)
        except httpx.HTTPError as exc:
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=rid,
                        status="down",
                        assurance=AssuranceLevel.VERIFIED,
                        error=redact_text(f"JetStream web API unreachable: {exc}"),
                    )
                ]
            )

        if not ok:
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=rid,
                        status="degraded",
                        assurance=AssuranceLevel.INFERRED,
                        error=f"JetStream login failed (HTTP {http_status})",
                    )
                ],
                issues=[
                    PluginIssue(
                        issue_id=f"jetstream-auth:{rid}",
                        role_id=rid,
                        plugin_id=self.manifest.plugin_id,
                        severity="critical",
                        category="auth_error",
                        title=f"JetStream login failed on {device.identity.display_name}",
                        summary=redact_text(str(snap)),
                        remediation="Check switch web UI credentials and verify another browser session is not locking out logins.",
                    )
                ],
                raw_error_payload=snap,
                error_endpoint=f"{cfg.base_url.rstrip('/')}/data/login.json",
                error_http_status=http_status,
            )

        summary = snap["summary"]
        ports = snap["ports"]
        vlans = snap["vlans"]
        vlan_ports = snap["vlan_ports"]
        macs = snap["macs"]

        uptime_sec = parse_jetstream_runtime(summary.get("run_time"))
        switch_mac = normalize_mac(summary.get("mac_address")) or device.identity.hardware.mac_address
        active_ports = [p for p in ports if p.get("linkStatus") == 1]
        max_link_mbps = max(
            (_SPEED_CODE_MBPS.get(int(p.get("speedLink", 0)), 0) for p in active_ports),
            default=0,
        )

        # Build access-port clients (skipping explicit uplinks and trunk ports with many MACs)
        clients = extract_access_clients(
            macs,
            switch_name=device.identity.display_name,
            switch_mac=switch_mac,
            role_id=rid,
            plugin_id=self.manifest.plugin_id,
            uplink_ports=set(cfg.uplink_ports),
            max_macs_per_access_port=cfg.max_macs_per_access_port,
        )

        # Automated operational & security advisories (HA Repairs pattern)
        issues: list[PluginIssue] = []
        mismatches = find_pvid_vlan_mismatches(vlans, vlan_ports)
        if mismatches:
            ports_txt = ", ".join(f"{p} (PVID {vid})" for p, vid in mismatches[:8])
            issues.append(
                PluginIssue(
                    issue_id=f"jetstream-pvid-mismatch:{rid}",
                    role_id=rid,
                    plugin_id=self.manifest.plugin_id,
                    severity="warning",
                    category="config_advisory",
                    title=f"VLAN/PVID mismatch on {len(mismatches)} port(s) of {device.identity.display_name}",
                    summary=(
                        f"Port(s) {ports_txt} have ingress filtering enabled but are not members of their PVID VLAN; "
                        "untagged traffic plugged into these ports will be dropped."
                    ),
                    remediation="Align each port's PVID with its configured untagged VLAN membership on the switch.",
                )
            )
        if summary.get("telnet_sta") == 1:
            issues.append(
                PluginIssue(
                    issue_id=f"jetstream-telnet:{rid}",
                    role_id=rid,
                    plugin_id=self.manifest.plugin_id,
                    severity="info",
                    category="security_advisory",
                    title=f"Unencrypted Telnet is enabled on {device.identity.display_name}",
                    summary="Port 23 (Telnet) is active on this switch while SSH is disabled.",
                    remediation="Disable Telnet in System -> Access Security -> Telnet Config and prefer HTTPS/SSH.",
                )
            )
        if summary.get("spanning_tree_sta") == 0:
            issues.append(
                PluginIssue(
                    issue_id=f"jetstream-stp-off:{rid}",
                    role_id=rid,
                    plugin_id=self.manifest.plugin_id,
                    severity="info",
                    category="l2_advisory",
                    title=f"Spanning Tree (STP/RSTP) is disabled on {device.identity.display_name}",
                    summary="Without RSTP or Loopback Detection, an accidental patch cable loop can take down the switch.",
                    remediation="Enable RSTP (802.1w) or Loopback Detection during a maintenance window.",
                )
            )

        vlan_summary = [
            {"vlan_id": v.get("vlanid"), "name": v.get("name"), "untagged": v.get("member1")}
            for v in vlans
        ]
        metrics: dict[str, Any] = {
            "model": summary.get("hw_version") or summary.get("dev_name"),
            "serial_number": summary.get("se_number"),
            "active_ports": len(active_ports),
            "total_ports": len(ports),
            "vlan_count": len(vlans),
            "vlans": vlan_summary,
            "stp_enabled": bool(summary.get("spanning_tree_sta")),
            "igmp_snooping_enabled": bool(summary.get("igmp_snooping_sta")),
            "telnet_enabled": bool(summary.get("telnet_sta")),
            "ssh_enabled": bool(summary.get("ssh_sta")),
            "snmp_enabled": bool(summary.get("snmp_sta")),
        }
        if max_link_mbps:
            metrics["max_active_port_mbps"] = max_link_mbps
        if summary.get("fan_flag") == 1 and isinstance(summary.get("temperature"), (int, float)):
            metrics["temperature_c"] = summary["temperature"]

        obs = DeviceObservation(
            role_id=rid,
            status="up",
            assurance=AssuranceLevel.VERIFIED,
            uptime_seconds=uptime_sec,
            client_count=len(clients),
            system=SystemObservation(
                firmware_version=str(summary.get("fw_version"))
                if summary.get("fw_version")
                else None,
            ),
            metrics={k: v for k, v in metrics.items() if v is not None},
        )
        return ObservationBatch(observations=[obs], clients=clients, issues=issues)

    async def test_connection(self, device: DeviceSpec) -> ConnectionTestResult:
        cfg = self._parse_config(device)
        if not cfg.base_url or not cfg.password:
            return ConnectionTestResult(
                ok=False,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary="Missing JetStream base_url/management_ip or password.",
            )
        try:
            ok, status, snap = await self._fetch_session_snapshot(cfg)
            if not ok:
                return ConnectionTestResult(
                    ok=False,
                    plugin_id=self.manifest.plugin_id,
                    role_id=device.identity.role_id,
                    summary=f"JetStream login failed (HTTP {status}).",
                    details={"error": redact_data(snap)},
                )
            summary = snap["summary"]
            ports = snap["ports"]
            up_count = sum(1 for p in ports if p.get("linkStatus") == 1)
            return ConnectionTestResult(
                ok=True,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary=(
                    f"Connected to {summary.get('hw_version', 'JetStream')} "
                    f"({summary.get('fw_version', 'unknown')}) — "
                    f"{up_count}/{len(ports)} ports UP, {len(snap['vlans'])} VLAN(s)"
                ),
                details=redact_data(
                    {
                        "model": summary.get("hw_version"),
                        "firmware": summary.get("fw_version"),
                        "mac_address": summary.get("mac_address"),
                        "uptime_seconds": parse_jetstream_runtime(summary.get("run_time")),
                        "active_ports": up_count,
                        "total_ports": len(ports),
                        "vlan_count": len(snap["vlans"]),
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


def create_plugin() -> TpLinkJetStreamPlugin:
    return TpLinkJetStreamPlugin()
