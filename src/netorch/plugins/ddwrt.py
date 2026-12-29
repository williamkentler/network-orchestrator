"""DD-WRT plugin (Silver Tier, Read-First) over serialized ``LOCAL_SSH``.

Specifically engineered to respect the fragile Dropbear SSH daemons and non-atomic
NVRAM storage on legacy consumer/SOHO routers running DD-WRT:
- ``supports_burst_mode = False`` (never hammered during 2s Burst Diagnostics).
- ``max_concurrency = 1`` and ``min_poll_interval_seconds = 30``.
- Batches all read-only telemetry (uptime, memory, load, NVRAM metadata, DHCP leases,
  ARP table, and Broadcom ``wl assoclist``) into ONE SSH command per poll.
- Never performs unattended NVRAM writes (intentionally omits ``IntentApplier``).
- Kills and reaps timed-out SSH subprocesses cleanly; validates host/user/port strictly.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from typing import Any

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
    ObservedSsid,
    PluginManifest,
)

_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]{1,253}$")
_SAFE_USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Single read-only POSIX probe command minimizing Dropbear SSH connection overhead
_DDWRT_PROBE_CMD = (
    "echo '===UPTIME==='; cat /proc/uptime 2>/dev/null; "
    "echo '===LOADAVG==='; cat /proc/loadavg 2>/dev/null; "
    "echo '===MEMINFO==='; head -n 6 /proc/meminfo 2>/dev/null; "
    "echo '===NVRAM==='; "
    "for k in router_name boardtype dist_type os_version lan_ipaddr wan_ipaddr wan_gateway "
    "wl0_mode wl0_ssid wl0_security_mode wl1_mode wl1_ssid wl1_security_mode "
    "dhcp_enable wshaper_enable vlan1ports; do "
    "echo \"$k=$(nvram get $k 2>/dev/null)\"; done; "
    "echo '===LEASES==='; cat /tmp/dnsmasq.leases 2>/dev/null || true; "
    "echo '===ARP==='; cat /proc/net/arp 2>/dev/null || true; "
    "echo '===WL==='; wl assoclist 2>/dev/null || true"
)


class DdwrtPluginConfig(BaseModel):
    """Typed driver.options schema for a DD-WRT router/AP."""

    host: str = Field(
        default="",
        description="Router IP or hostname. Defaults to device management_ip.",
    )
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="root", description="DD-WRT SSH username (usually root)")
    identity_file: str | None = Field(
        default=None,
        description="Optional path to SSH private key file (recommended over passwords).",
    )
    legacy_ssh_algorithms: bool = Field(
        default=True,
        description="Enable +ssh-rsa host/pubkey algorithms for older DD-WRT Dropbear SSH daemons.",
    )
    strict_host_key_checking: str = Field(
        default="accept-new",
        description="OpenSSH StrictHostKeyChecking mode ('yes', 'accept-new', or 'no').",
    )
    timeout_seconds: float = Field(default=12.0, ge=2.0, le=30.0)


def validate_ssh_target(host: str, username: str) -> bool:
    """Validate SSH host and username against flag injection or shell metacharacters."""
    if not host or host.startswith("-") or not _SAFE_HOST_RE.match(host):
        return False
    if not username or username.startswith("-") or not _SAFE_USER_RE.match(username):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_multicast or ip.is_unspecified:
            return False
    except ValueError:
        pass
    return True


def parse_ddwrt_snapshot(
    stdout: str,
    *,
    role_id: str,
    device_name: str,
    plugin_id: str = "ddwrt",
) -> tuple[dict[str, Any], list[ObservedClient]]:
    """Parse the delimited multi-section DD-WRT SSH probe output into metrics and clients."""
    sections: dict[str, list[str]] = {}
    current = ""
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("===") and stripped.endswith("===") and len(stripped) > 6:
            current = stripped.strip("=")
            sections.setdefault(current, [])
        elif current:
            sections[current].append(line)

    # 1. Uptime
    uptime_seconds: int | None = None
    for line in sections.get("UPTIME", []):
        parts = line.split()
        if parts:
            try:
                uptime_seconds = int(float(parts[0]))
                break
            except ValueError:
                pass

    # 2. Load average
    load_1m: float | None = None
    for line in sections.get("LOADAVG", []):
        parts = line.split()
        if parts:
            try:
                load_1m = round(float(parts[0]), 2)
                break
            except ValueError:
                pass

    # 3. Memory (/proc/meminfo in kB)
    mem_kb: dict[str, int] = {}
    for line in sections.get("MEMINFO", []):
        m = re.match(r"^(\w+):\s+(\d+)", line.strip())
        if m:
            mem_kb[m.group(1)] = int(m.group(2))
    mem_pct: float | None = None
    if mem_kb.get("MemTotal", 0) > 0:
        avail = mem_kb.get(
            "MemAvailable",
            mem_kb.get("MemFree", 0) + mem_kb.get("Buffers", 0) + mem_kb.get("Cached", 0),
        )
        mem_pct = round(max(0.0, min(100.0, ((mem_kb["MemTotal"] - avail) / mem_kb["MemTotal"]) * 100.0)), 1)

    # 4. NVRAM key=value pairs
    nvram: dict[str, str] = {}
    for line in sections.get("NVRAM", []):
        if "=" in line:
            k, v = line.split("=", 1)
            k_clean = k.strip()
            v_clean = v.strip()
            if k_clean and v_clean:
                nvram[k_clean] = v_clean

    # 5. Clients: DHCP leases + /proc/net/arp + Broadcom wl assoclist
    clients_by_mac: dict[str, ObservedClient] = {}

    for line in sections.get("LEASES", []):
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        mac = normalize_mac(parts[1])
        if not mac:
            continue
        ip = parts[2] if parts[2] != "*" else None
        host = parts[3] if parts[3] != "*" else None
        clients_by_mac[mac] = ObservedClient(
            mac_address=mac,
            ip_address=ip,
            name=host,
            wireless=False,
            source_plugin=plugin_id,
            source_role_id=role_id,
        )

    for line in sections.get("ARP", []):
        parts = line.split()
        if len(parts) < 4 or parts[0] == "IP":
            continue
        ip = parts[0]
        flags = parts[2]
        mac = normalize_mac(parts[3])
        if not mac or mac == "00:00:00:00:00:00" or flags == "0x0":
            continue
        existing = clients_by_mac.get(mac)
        if existing:
            if not existing.ip_address:
                clients_by_mac[mac] = existing.model_copy(update={"ip_address": ip})
        else:
            clients_by_mac[mac] = ObservedClient(
                mac_address=mac,
                ip_address=ip,
                wireless=False,
                source_plugin=plugin_id,
                source_role_id=role_id,
            )

    primary_ssid = nvram.get("wl0_ssid") or nvram.get("wl1_ssid")
    for line in sections.get("WL", []):
        # Format: "assoclist AA:BB:CC:DD:EE:FF"
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].lower() == "assoclist":
            mac = normalize_mac(parts[1])
            if not mac:
                continue
            existing = clients_by_mac.get(mac)
            if existing:
                clients_by_mac[mac] = existing.model_copy(
                    update={
                        "wireless": True,
                        "ssid": primary_ssid or existing.ssid,
                        "ap_name": device_name,
                    }
                )
            else:
                clients_by_mac[mac] = ObservedClient(
                    mac_address=mac,
                    wireless=True,
                    ssid=primary_ssid,
                    ap_name=device_name,
                    source_plugin=plugin_id,
                    source_role_id=role_id,
                )

    parsed = {
        "uptime_seconds": uptime_seconds,
        "load_1m": load_1m,
        "cpu_pct": round(min(100.0, load_1m * 100.0), 1) if load_1m is not None else None,
        "mem_pct": mem_pct,
        "nvram": nvram,
    }
    return parsed, list(clients_by_mac.values())


class DdwrtPlugin(BasePlugin):
    """Silver-tier read-first DD-WRT plugin over serialized SSH."""

    manifest = PluginManifest(
        plugin_id="ddwrt",
        display_name="DD-WRT (Serialized Read-Only SSH)",
        version="0.1.0",
        description="Safe read-first SSH monitoring for legacy DD-WRT routers/APs with Burst Mode opt-out and zero unattended NVRAM writes.",
        quality_tier=DriverQualityTier.SILVER,
        management_scope=ManagementScope.STANDALONE_DEVICE,
        transport_class=TransportClass.LOCAL_SSH,
        supports_atomic_rollback=False,
        supports_burst_mode=False,
        default_poll_interval_seconds=60,
        min_poll_interval_seconds=30,
        default_timeout_seconds=15.0,
        max_concurrency=1,
        config_schema=DdwrtPluginConfig.model_json_schema(),
    )

    def __init__(self, *, ssh_runner: Any | None = None) -> None:
        # Optional injectable async runner for deterministic unit testing
        self._ssh_runner = ssh_runner

    @staticmethod
    def _parse_config(device: DeviceSpec) -> DdwrtPluginConfig:
        opts = dict(device.driver.options)
        if not opts.get("host") and device.management_ip:
            opts["host"] = device.management_ip
        return DdwrtPluginConfig.model_validate(opts)

    async def _run_ssh_probe(self, cfg: DdwrtPluginConfig) -> tuple[int, str, str]:
        if self._ssh_runner is not None:
            return await self._ssh_runner(cfg, _DDWRT_PROBE_CMD)

        if not validate_ssh_target(cfg.host, cfg.username):
            return 2, "", f"Invalid SSH host or username: {cfg.host!r}"

        strict_opt = (
            cfg.strict_host_key_checking
            if cfg.strict_host_key_checking in ("yes", "accept-new", "no")
            else "accept-new"
        )
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={int(max(2, min(10, cfg.timeout_seconds - 2)))}",
            "-o",
            f"StrictHostKeyChecking={strict_opt}",
            "-p",
            str(cfg.port),
        ]
        if cfg.legacy_ssh_algorithms:
            cmd.extend(
                [
                    "-o",
                    "HostKeyAlgorithms=+ssh-rsa",
                    "-o",
                    "PubkeyAcceptedAlgorithms=+ssh-rsa",
                ]
            )
        if cfg.identity_file:
            cmd.extend(["-i", cfg.identity_file])

        cmd.extend([f"{cfg.username}@{cfg.host}", _DDWRT_PROBE_CMD])

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            return 127, "", f"ssh binary unavailable: {exc}"

        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=cfg.timeout_seconds
            )
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, "", f"SSH probe timed out after {cfg.timeout_seconds}s"

        return (
            proc.returncode or 0,
            stdout_b.decode("utf-8", errors="ignore"),
            stderr_b.decode("utf-8", errors="ignore"),
        )

    async def probe_capabilities(
        self,
        device: DeviceSpec,
        managed_children: list[DeviceSpec],
    ) -> list[CapabilityProfile]:
        cfg = self._parse_config(device)
        has_wifi_mode = device.operating_mode in ("router_with_ap", "ap", None)

        caps: dict[str, CapabilitySupport] = {
            CapabilityKey.DHCP_SERVER: CapabilitySupport(
                level="read_only",
                assurance=AssuranceLevel.INFERRED,
                note="DD-WRT DHCP leases readable via SSH; automated NVRAM writes disabled for safety",
            ),
            CapabilityKey.WLAN_MULTI_SSID: CapabilitySupport(
                level="read_only" if has_wifi_mode else "none",
                assurance=AssuranceLevel.INFERRED,
                note=(
                    "DD-WRT wireless config observable read-only (no atomic rollback)"
                    if has_wifi_mode
                    else "AP radio disabled on this DD-WRT router"
                ),
            ),
            CapabilityKey.QOS_UPLOAD_SHAPING: CapabilitySupport(
                level="partial",
                assurance=AssuranceLevel.INFERRED,
                note="Legacy DD-WRT HTB/TBF QoS only (no modern CAKE SQM)",
            ),
            CapabilityKey.ROUTING_VLANS: CapabilitySupport(
                level="partial",
                assurance=AssuranceLevel.INFERRED,
                note="NVRAM VLAN tagging is fragile and non-atomic; read-only inspection only",
            ),
            CapabilityKey.WAN_MULTI_WAN_FAILOVER: CapabilitySupport(
                level="none",
                assurance=AssuranceLevel.INFERRED,
                note="DD-WRT does not provide verified multi-WAN failover",
            ),
            CapabilityKey.OBSERVABILITY_CLIENTS: CapabilitySupport(
                level="full",
                assurance=AssuranceLevel.INFERRED,
                note="Combines /tmp/dnsmasq.leases, /proc/net/arp, and wl assoclist",
            ),
            CapabilityKey.WLAN_SSID_CRUD: CapabilitySupport(
                level="none",
                assurance=AssuranceLevel.VERIFIED,
                note="DD-WRT NVRAM commits are non-atomic; read-only monitoring enforced",
            ),
        }

        if cfg.host:
            rc, stdout, _ = await self._run_ssh_probe(cfg)
            if rc == 0 and stdout.strip():
                parsed, _ = parse_ddwrt_snapshot(
                    stdout, role_id=device.identity.role_id, device_name=device.identity.display_name
                )
                nv = parsed["nvram"]
                wl_active = bool(nv.get("wl0_ssid") or nv.get("wl1_ssid")) and nv.get("wl0_mode") != "disabled"
                caps[CapabilityKey.OBSERVABILITY_CLIENTS] = CapabilitySupport(
                    level="full", assurance=AssuranceLevel.VERIFIED
                )
                caps[CapabilityKey.DHCP_SERVER] = CapabilitySupport(
                    level="read_only" if nv.get("dhcp_enable", "1") != "0" else "none",
                    assurance=AssuranceLevel.VERIFIED,
                    note="DD-WRT dnsmasq observed via SSH (read-only safe mode)",
                )
                caps[CapabilityKey.WLAN_MULTI_SSID] = CapabilitySupport(
                    level="read_only" if wl_active else "none",
                    assurance=AssuranceLevel.VERIFIED,
                    note=(
                        f"Active SSID(s): {', '.join(s for s in (nv.get('wl0_ssid'), nv.get('wl1_ssid')) if s)}"
                        if wl_active
                        else "Wireless AP disabled or absent"
                    ),
                )
                caps[CapabilityKey.QOS_UPLOAD_SHAPING] = CapabilitySupport(
                    level="partial",
                    assurance=AssuranceLevel.VERIFIED,
                    note=(
                        "DD-WRT QoS enabled (legacy HTB)"
                        if nv.get("wshaper_enable") == "1"
                        else "DD-WRT QoS disabled (legacy HTB only)"
                    ),
                )

        caps.update(device.capability_overrides)
        return [
            CapabilityProfile(
                role_id=device.identity.role_id,
                driver_name=self.manifest.plugin_id,
                management_scope=self.manifest.management_scope,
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
        if not cfg.host:
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=rid,
                        status="unknown",
                        assurance=AssuranceLevel.INFERRED,
                        error="No DD-WRT host or management_ip configured",
                    )
                ]
            )

        rc, stdout, stderr = await self._run_ssh_probe(cfg)
        if rc != 0:
            err_msg = redact_text(stderr.strip() or f"SSH exited with code {rc}")
            is_auth = any(
                tok in stderr.lower()
                for tok in ("permission denied", "publickey", "authentication failed")
            )
            status = "degraded" if is_auth else "down"
            issues = (
                [
                    PluginIssue(
                        issue_id=f"ddwrt-ssh-auth:{rid}",
                        role_id=rid,
                        plugin_id=self.manifest.plugin_id,
                        severity="warning",
                        category="auth_error",
                        title=f"DD-WRT SSH key authentication failed on {device.identity.display_name}",
                        summary=err_msg,
                        remediation="Add the orchestrator public key to DD-WRT Services -> Secure Shell -> Authorized Keys.",
                    )
                ]
                if is_auth
                else []
            )
            return ObservationBatch(
                observations=[
                    DeviceObservation(
                        role_id=rid,
                        status=status,
                        assurance=AssuranceLevel.VERIFIED,
                        error=err_msg,
                    )
                ],
                issues=issues,
            )

        parsed, clients = parse_ddwrt_snapshot(
            stdout,
            role_id=rid,
            device_name=device.identity.display_name,
            plugin_id=self.manifest.plugin_id,
        )
        nv = parsed["nvram"]
        fw = " ".join(x for x in (nv.get("dist_type"), nv.get("os_version")) if x) or None

        obs = DeviceObservation(
            role_id=rid,
            status="up",
            assurance=AssuranceLevel.VERIFIED,
            uptime_seconds=parsed["uptime_seconds"],
            client_count=len(clients),
            system=SystemObservation(
                cpu_pct=parsed["cpu_pct"],
                memory_pct=parsed["mem_pct"],
                load_1m=parsed["load_1m"],
                firmware_version=fw,
            ),
            metrics={
                k: v
                for k, v in {
                    "router_name": nv.get("router_name"),
                    "boardtype": nv.get("boardtype"),
                    "lan_ip": nv.get("lan_ipaddr"),
                    "wan_ip": nv.get("wan_ipaddr"),
                    "wan_gateway": nv.get("wan_gateway"),
                    "wl0_ssid": nv.get("wl0_ssid"),
                    "wl1_ssid": nv.get("wl1_ssid"),
                    "cpu_util": parsed["cpu_pct"],
                    "mem_util": parsed["mem_pct"],
                }.items()
                if v is not None
            },
        )

        # Synthesize ObservedSsid entries from wl0/wl1 NVRAM state
        ssids_by_name: dict[str, set[str]] = {}
        for key, band in (("wl0_ssid", "2.4GHz"), ("wl1_ssid", "5GHz")):
            mode_key = key.replace("_ssid", "_mode")
            name = nv.get(key)
            if name and nv.get(mode_key) != "disabled":
                ssids_by_name.setdefault(name, set()).add(band)
        wan_gw = nv.get("wan_gateway", "")
        is_air_gapped = not wan_gw or wan_gw == "0.0.0.0"
        sec = nv.get("wl0_security_mode") or nv.get("wl1_security_mode")
        ssids = [
            ObservedSsid(
                ssid=s_name,
                provider_plugin=self.manifest.plugin_id,
                source_role_id=rid,
                broadcast_role_ids=[rid],
                bands=sorted(bands),
                guest_isolated=False,
                local_access="air_gapped_local_only" if is_air_gapped else "full_lan",
                internet_access="blocked" if is_air_gapped else "allowed",
                security=sec.upper() if sec else None,
            )
            for s_name, bands in sorted(ssids_by_name.items())
        ]
        return ObservationBatch(observations=[obs], clients=clients, ssids=ssids)

    async def test_connection(self, device: DeviceSpec) -> ConnectionTestResult:
        cfg = self._parse_config(device)
        if not cfg.host:
            return ConnectionTestResult(
                ok=False,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary="Missing DD-WRT host / management_ip.",
            )
        rc, stdout, stderr = await self._run_ssh_probe(cfg)
        if rc != 0:
            return ConnectionTestResult(
                ok=False,
                plugin_id=self.manifest.plugin_id,
                role_id=device.identity.role_id,
                summary=redact_text(f"SSH probe failed (rc={rc}): {stderr.strip()}"),
            )
        parsed, clients = parse_ddwrt_snapshot(
            stdout, role_id=device.identity.role_id, device_name=device.identity.display_name
        )
        nv = parsed["nvram"]
        return ConnectionTestResult(
            ok=True,
            plugin_id=self.manifest.plugin_id,
            role_id=device.identity.role_id,
            summary=(
                f"Connected to DD-WRT '{nv.get('router_name', cfg.host)}' "
                f"({nv.get('os_version', 'unknown version')}), {len(clients)} client(s)"
            ),
            details=redact_data(
                {
                    "router_name": nv.get("router_name"),
                    "os_version": nv.get("os_version"),
                    "uptime_seconds": parsed["uptime_seconds"],
                    "client_count": len(clients),
                    "wl0_ssid": nv.get("wl0_ssid"),
                }
            ),
        )


def create_plugin() -> DdwrtPlugin:
    return DdwrtPlugin()
