"""Built-in LAN Discovery plugin implementing the ``DiscoverySource`` trait.

Hardened against SSRF and subprocess leaks:
- Strictly restricts HTTP/SNMP banner probes to RFC 1918 private LAN IPv4 addresses
  (blocks loopback 127.0.0.0/8, link-local/metadata 169.254.0.0/16, multicast, and public IPs).
- Kills and reaps timed-out ``ip neigh`` / ``arp`` subprocesses cleanly.
"""

from __future__ import annotations

import asyncio
import ipaddress
import platform
import re
import socket

import httpx

from ..models import DriverQualityTier, ManagementScope, TransportClass
from .contracts import BasePlugin, DiscoveryContext, DiscoveryFact, PluginManifest

_LINUX_NEIGH_RE = re.compile(
    r"^(\d+\.\d+\.\d+\.\d+)\s+dev\s+\S+\s+lladdr\s+([0-9a-fA-F:]{17})\s+(\S+)"
)
_WIN_ARP_RE = re.compile(r"^\s*(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F-]{17})\s+(\S+)")
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

_RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

# Minimal SNMPv2c GET request for community "public", OID 1.3.6.1.2.1.1.1.0 (sysDescr.0)
_SNMPV2C_SYSDESCR_REQ = bytes.fromhex(
    "302902010104067075626c6963a01c020412345678020100020100300e300c06082b060102010101000500"
)


def is_allowed_lan_probe_ip(ip_str: str) -> bool:
    """SSRF guard: allow strictly RFC 1918 private LAN IPv4 literals only."""
    try:
        ip = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    if not isinstance(ip, ipaddress.IPv4Address):
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    return any(ip in net for net in _RFC1918_NETS)


def normalize_mac(mac: str | None) -> str | None:
    if not mac:
        return None
    cleaned = mac.strip().upper().replace("-", ":")
    return cleaned if len(cleaned) == 17 else None


def parse_arp_output(text: str) -> list[dict[str, str]]:
    """Parse ``ip neigh`` (Linux) or ``arp -a`` (Windows) output into {ip, mac, state} entries."""
    entries: list[dict[str, str]] = []
    for line in text.splitlines():
        m_lin = _LINUX_NEIGH_RE.match(line.strip())
        if m_lin:
            mac = normalize_mac(m_lin.group(2))
            if mac:
                entries.append({"ip": m_lin.group(1), "mac": mac, "state": m_lin.group(3)})
            continue
        m_win = _WIN_ARP_RE.match(line)
        if m_win:
            mac = normalize_mac(m_win.group(2))
            if mac and mac != "FF:FF:FF:FF:FF:FF":
                entries.append({"ip": m_win.group(1), "mac": mac, "state": m_win.group(3)})
    return entries


async def read_local_arp_table() -> list[dict[str, str]]:
    """Read local OS neighbor table without requiring root privileges."""
    is_win = platform.system().lower().startswith("win")
    cmd = ["arp", "-a"] if is_win else ["ip", "-4", "neigh", "show"]
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
        return parse_arp_output((stdout or b"").decode("utf-8", errors="replace"))
    except TimeoutError:
        if proc is not None:
            proc.kill()
            await proc.wait()
        return []
    except OSError:
        return []


async def probe_http_banner(ip: str, *, timeout_s: float = 1.5) -> tuple[str | None, str | None, list[int]]:
    """Strictly read-only GET / banner check on RFC 1918 LAN IPs only (never sends credentials)."""
    if not is_allowed_lan_probe_ip(ip):
        return None, None, []

    title: str | None = None
    server: str | None = None
    open_ports: list[int] = []

    async with httpx.AsyncClient(verify=False, timeout=timeout_s, follow_redirects=False) as client:
        for scheme, port in (("http", 80), ("https", 443)):
            try:
                resp = await client.get(f"{scheme}://{ip}:{port}/")
                open_ports.append(port)
                if not server and resp.headers.get("server"):
                    server = resp.headers["server"][:80]
                if not title and resp.text:
                    m = _HTML_TITLE_RE.search(resp.text[:4096])
                    if m:
                        cleaned = re.sub(r"\s+", " ", m.group(1)).strip()
                        if cleaned:
                            title = cleaned[:100]
            except httpx.HTTPError:
                continue
    return title, server, open_ports


def _extract_snmp_octet_string(packet: bytes) -> str | None:
    oid_marker = bytes.fromhex("06082b06010201010100")
    idx = packet.find(oid_marker)
    if idx == -1:
        return None
    pos = idx + len(oid_marker)
    if pos + 2 >= len(packet) or packet[pos] != 0x04:
        return None
    length = packet[pos + 1]
    start = pos + 2
    if length & 0x80:
        num_len_bytes = length & 0x7F
        if start + num_len_bytes > len(packet):
            return None
        length = int.from_bytes(packet[start : start + num_len_bytes], "big")
        start += num_len_bytes
    raw = packet[start : start + length]
    return raw.decode("utf-8", errors="replace").strip()[:160] or None


async def probe_snmp_sysdescr(ip: str, *, timeout_s: float = 1.0) -> str | None:
    """Send a single read-only SNMPv2c 'public' sysDescr.0 UDP query to an RFC 1918 LAN IP."""
    if not is_allowed_lan_probe_ip(ip):
        return None

    loop = asyncio.get_running_loop()

    def _sync_query() -> str | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout_s)
        try:
            sock.sendto(_SNMPV2C_SYSDESCR_REQ, (ip, 161))
            data, _ = sock.recvfrom(2048)
            return _extract_snmp_octet_string(data)
        except OSError:
            return None
        finally:
            sock.close()

    return await loop.run_in_executor(None, _sync_query)


class LanDiscoveryPlugin(BasePlugin):
    """Built-in DiscoverySource plugin for local ARP, HTTP banners, and SNMPv2c sysDescr."""

    manifest = PluginManifest(
        plugin_id="lan_discovery",
        display_name="LAN Discovery (ARP / HTTP / SNMP)",
        version="0.1.0",
        description="Discovers RFC 1918 LAN hosts via OS neighbor tables and safe read-only HTTP/SNMP probes.",
        quality_tier=DriverQualityTier.BRONZE,
        management_scope=ManagementScope.INFRA_SENSOR,
        transport_class=TransportClass.SNMP_READONLY,
        supports_burst_mode=False,
        default_poll_interval_seconds=300,
        min_poll_interval_seconds=30,
        default_timeout_seconds=15.0,
        max_concurrency=1,
    )

    def __init__(self, *, max_banner_probes: int = 8) -> None:
        self.max_banner_probes = max_banner_probes

    async def collect_facts(self, context: DiscoveryContext) -> list[DiscoveryFact]:
        facts_by_mac: dict[str, DiscoveryFact] = {}

        for entry in await read_local_arp_table():
            mac = entry["mac"]
            facts_by_mac[mac] = DiscoveryFact(
                mac_address=mac,
                ip_address=entry["ip"],
                source_name="local_arp",
                arp_state=entry["state"],
            )

        if context.active_probing_allowed:
            targets: dict[str, str] = {}
            for mac, ip in context.known_unmodeled_ips:
                norm = normalize_mac(mac)
                if norm and ip and is_allowed_lan_probe_ip(ip):
                    targets[norm] = ip
            for mac, fact in facts_by_mac.items():
                if fact.ip_address and mac not in targets and is_allowed_lan_probe_ip(fact.ip_address):
                    targets[mac] = fact.ip_address

            probe_list = list(targets.items())[: self.max_banner_probes]

            async def _probe_one(mac: str, ip: str) -> None:
                (title, server, ports), sys_descr = await asyncio.gather(
                    probe_http_banner(ip),
                    probe_snmp_sysdescr(ip),
                )
                if not (ports or sys_descr):
                    return
                existing = facts_by_mac.get(mac)
                if existing is not None:
                    existing.http_title = title
                    existing.http_server = server
                    existing.open_ports = ports
                    existing.snmp_sys_descr = sys_descr
                else:
                    facts_by_mac[mac] = DiscoveryFact(
                        mac_address=mac,
                        ip_address=ip,
                        source_name="http_snmp_banner",
                        http_title=title,
                        http_server=server,
                        open_ports=ports,
                        snmp_sys_descr=sys_descr,
                    )

            if probe_list:
                await asyncio.gather(*(_probe_one(m, ip) for m, ip in probe_list))

        return list(facts_by_mac.values())


def create_plugin() -> LanDiscoveryPlugin:
    return LanDiscoveryPlugin()
