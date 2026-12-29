"""Lightweight LAN Discovery & Device Fingerprinting Engine.

Zero heavy dependencies (fits comfortably on Raspberry Pi 3):
- Built-in OUI vendor prefix table (network, AV, IoT, server, consumer gateway vendors)
- Local OS ARP/Neighbor table reader (``ip neigh`` on Linux, ``arp -a`` on Windows)
- Cross-references Omada controller ``/clients`` + local ARP against ``topology.yaml``
  to highlight unmodeled/mystery devices along with their switch, port, VLAN, and uptime
- Safe, strictly read-only passive HTTP banner/title probe (GET / only, short timeout,
  never attempts login/writes so consumer gateway lockout counters are never tripped)
- Minimal zero-dependency SNMPv2c ``sysDescr`` (OID 1.3.6.1.2.1.1.1.0) UDP read probe
"""

from __future__ import annotations

import asyncio
import platform
import re
import socket
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ..models import SiteBundle
from ..redaction import redact_data

# Compact OUI lookup table (uppercase XX:XX:XX -> vendor / likely category)
OUI_VENDORS: dict[str, tuple[str, str]] = {
    # TP-Link
    "74:FE:CE": ("TP-Link", "network"),
    "3C:64:CF": ("TP-Link", "network"),
    "DC:62:79": ("TP-Link", "network"),
    "98:25:4A": ("TP-Link", "network"),
    "50:C7:BF": ("TP-Link", "network"),
    "B0:95:75": ("TP-Link", "network"),
    "E8:48:B8": ("TP-Link", "network"),
    "C0:06:C3": ("TP-Link", "network"),
    # Netgear
    "3C:37:86": ("Netgear", "network"),
    "A4:2B:8C": ("Netgear", "network"),
    "28:C6:8E": ("Netgear", "network"),
    "C4:04:15": ("Netgear", "network"),
    "E0:46:9A": ("Netgear", "network"),
    # Ubiquiti
    "78:8A:20": ("Ubiquiti", "network"),
    "FC:EC:DA": ("Ubiquiti", "network"),
    "24:5A:4C": ("Ubiquiti", "network"),
    "74:AC:B9": ("Ubiquiti", "network"),
    # MikroTik
    "48:A9:8A": ("MikroTik", "network"),
    "DC:2C:6E": ("MikroTik", "network"),
    "C4:AD:34": ("MikroTik", "network"),
    # Raspberry Pi
    "D8:3A:DD": ("Raspberry Pi", "compute"),
    "DC:A6:32": ("Raspberry Pi", "compute"),
    "E4:5F:01": ("Raspberry Pi", "compute"),
    "B8:27:EB": ("Raspberry Pi", "compute"),
    "2C:CF:67": ("Raspberry Pi", "compute"),
    # Consumer ISP Gateways (Technicolor / Sagemcom / Arcadyan / AVM)
    "BC:30:D9": ("Technicolor / ISP Gateway", "gateway"),
    "A4:91:B1": ("Technicolor / ISP Gateway", "gateway"),
    "E0:B9:E5": ("Technicolor / ISP Gateway", "gateway"),
    "7C:03:D8": ("Sagemcom / ISP Gateway", "gateway"),
    "3C:A6:2F": ("AVM FRITZ!Box", "gateway"),
    # Cameras / Security / IoT
    "54:C4:15": ("Hikvision", "camera_iot"),
    "C0:56:E3": ("Hikvision", "camera_iot"),
    "BC:AD:28": ("Hikvision", "camera_iot"),
    "C4:DB:AD": ("Ring", "camera_iot"),
    "34:3E:A4": ("Ring", "camera_iot"),
    "B0:09:DA": ("Ring", "camera_iot"),
    # AV / Broadcast / Audio
    "00:1D:C1": ("Audinate (Dante)", "av"),
    "7C:2E:0D": ("Blackmagic Design", "av"),
    "00:0A:92": ("PreSonus", "av"),
    "00:15:C5": ("Dell", "compute"),
    # PC / Motherboard vendors
    "18:C0:4D": ("Gigabyte", "compute"),
    "74:56:3C": ("Gigabyte", "compute"),
    "4C:CC:6A": ("MSI", "compute"),
    "00:E0:4C": ("Realtek", "compute"),
    "8C:52:19": ("Sharp / Consumer Electronics", "endpoint"),
}

_LINUX_NEIGH_RE = re.compile(
    r"^(\d+\.\d+\.\d+\.\d+)\s+dev\s+\S+\s+lladdr\s+([0-9a-fA-F:]{17})\s+(\S+)"
)
_WIN_ARP_RE = re.compile(
    r"^\s*(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F-]{17})\s+(\S+)"
)
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

# Pre-encoded minimal SNMPv2c GET request for community "public", OID 1.3.6.1.2.1.1.1.0 (sysDescr.0)
_SNMPV2C_SYSDESCR_REQ = bytes.fromhex(
    "302902010104067075626c6963a01c020412345678020100020100300e300c06082b060102010101000500"
)


class DiscoveredDevice(BaseModel):
    """Unified discovery record combining controller clients, ARP, OUI, and safe banner probes."""

    mac_address: str
    ip_address: str | None = None
    hostname: str | None = None
    vendor: str = "Unknown"
    likely_category: str = "unknown"
    modeled_role_id: str | None = None
    is_modeled: bool = False
    sources: list[str] = Field(default_factory=list)
    switch_name: str | None = None
    switch_port: int | None = None
    ap_name: str | None = None
    ssid: str | None = None
    vlan_id: int | None = None
    uptime_seconds: int | None = None
    arp_state: str | None = None
    http_title: str | None = None
    http_server: str | None = None
    snmp_sys_descr: str | None = None
    open_ports: list[int] = Field(default_factory=list)
    last_discovered_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def normalize_mac(mac: str | None) -> str | None:
    if not mac:
        return None
    cleaned = mac.strip().upper().replace("-", ":")
    return cleaned if len(cleaned) == 17 else None


def lookup_oui(mac: str) -> tuple[str, str]:
    """Return (vendor_name, category) for a normalized MAC address."""
    norm = normalize_mac(mac)
    if not norm:
        return ("Unknown", "unknown")
    prefix = norm[:8]
    if prefix in OUI_VENDORS:
        return OUI_VENDORS[prefix]
    # Check locally administered bit (second hex char in {2,6,A,E}) — randomized MAC (phones/Macs)
    if norm[1] in ("2", "6", "A", "E"):
        return ("Randomized / Private MAC (Mobile/Laptop)", "client_random_mac")
    return ("Unknown", "unknown")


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
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
        return parse_arp_output((stdout or b"").decode("utf-8", errors="replace"))
    except (OSError, TimeoutError):
        return []


async def probe_http_banner(ip: str, *, timeout_s: float = 1.5) -> tuple[str | None, str | None, list[int]]:
    """Strictly read-only GET / banner check on ports 80 and 443 (never sends credentials)."""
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
    """Extract the sysDescr OCTET STRING from a minimal SNMPv2c GET-RESPONSE packet."""
    # Look for the OID bytes 1.3.6.1.2.1.1.1.0 (06 08 2b 06 01 02 01 01 01 00) followed by 0x04 (OCTET STRING)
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
    """Send a single read-only SNMPv2c 'public' sysDescr.0 UDP query to port 161."""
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


class DiscoveryEngine:
    """Correlates controller clients, local ARP table, OUI vendors, and safe banners."""

    def __init__(self, bundle: SiteBundle) -> None:
        self.bundle = bundle
        self.last_results: list[DiscoveredDevice] = []

    def _modeled_lookups(self) -> tuple[dict[str, str], dict[str, str]]:
        by_mac: dict[str, str] = {}
        by_ip: dict[str, str] = {}
        for dev in self.bundle.topology.devices:
            if dev.identity.hardware.mac_address:
                by_mac[dev.identity.hardware.mac_address] = dev.identity.role_id
            if dev.management_ip:
                by_ip[dev.management_ip] = dev.identity.role_id
        return by_mac, by_ip

    async def discover(
        self,
        controller_clients: list[dict[str, Any]],
        *,
        include_arp: bool = True,
        probe_unmodeled_banners: bool = True,
        max_banner_probes: int = 8,
    ) -> list[DiscoveredDevice]:
        by_mac_role, by_ip_role = self._modeled_lookups()
        merged: dict[str, DiscoveredDevice] = {}

        # 1. Ingest controller client table (Omada /clients)
        for c in controller_clients:
            mac = normalize_mac(str(c.get("mac") or ""))
            if not mac:
                continue
            vendor, cat = lookup_oui(mac)
            ip = str(c.get("ip")) if c.get("ip") else None
            role_id = by_mac_role.get(mac) or (by_ip_role.get(ip) if ip else None)
            merged[mac] = DiscoveredDevice(
                mac_address=mac,
                ip_address=ip,
                hostname=str(c.get("name")) if c.get("name") else None,
                vendor=vendor,
                likely_category=cat,
                modeled_role_id=role_id,
                is_modeled=role_id is not None,
                sources=["controller_clients"],
                switch_name=str(c.get("switch_name")) if c.get("switch_name") else None,
                switch_port=int(c["port"]) if isinstance(c.get("port"), int) else None,
                ap_name=str(c.get("ap_name")) if c.get("ap_name") else None,
                ssid=str(c.get("ssid")) if c.get("ssid") else None,
                vlan_id=int(c["vid"]) if isinstance(c.get("vid"), int) else None,
                uptime_seconds=int(c["uptime_seconds"])
                if isinstance(c.get("uptime_seconds"), int)
                else None,
            )

        # 2. Merge local OS ARP/neighbor table
        if include_arp:
            for entry in await read_local_arp_table():
                mac = entry["mac"]
                ip = entry["ip"]
                if mac in merged:
                    rec = merged[mac]
                    if not rec.ip_address:
                        rec.ip_address = ip
                    rec.arp_state = entry["state"]
                    if "local_arp" not in rec.sources:
                        rec.sources.append("local_arp")
                    if not rec.is_modeled and ip in by_ip_role:
                        rec.modeled_role_id = by_ip_role[ip]
                        rec.is_modeled = True
                else:
                    vendor, cat = lookup_oui(mac)
                    role_id = by_mac_role.get(mac) or by_ip_role.get(ip)
                    merged[mac] = DiscoveredDevice(
                        mac_address=mac,
                        ip_address=ip,
                        vendor=vendor,
                        likely_category=cat,
                        modeled_role_id=role_id,
                        is_modeled=role_id is not None,
                        sources=["local_arp"],
                        arp_state=entry["state"],
                    )

        # 3. Safe read-only banner + SNMP sysDescr probe for unmodeled devices that have an IP
        if probe_unmodeled_banners:
            candidates = [
                d for d in merged.values() if not d.is_modeled and d.ip_address is not None
            ][:max_banner_probes]

            async def _enrich(dev: DiscoveredDevice) -> None:
                assert dev.ip_address is not None
                (title, server, ports), sys_descr = await asyncio.gather(
                    probe_http_banner(dev.ip_address),
                    probe_snmp_sysdescr(dev.ip_address),
                )
                dev.http_title = title
                dev.http_server = server
                dev.open_ports = ports
                dev.snmp_sys_descr = sys_descr
                if ports and "http_banner" not in dev.sources:
                    dev.sources.append("http_banner")
                if sys_descr and "snmp_sysdescr" not in dev.sources:
                    dev.sources.append("snmp_sysdescr")

            if candidates:
                await asyncio.gather(*(_enrich(d) for d in candidates))

        results = sorted(
            merged.values(),
            key=lambda d: (d.is_modeled, d.switch_name or "zzz", d.switch_port or 999, d.mac_address),
        )
        self.last_results = [DiscoveredDevice.model_validate(redact_data(r.model_dump())) for r in results]
        return self.last_results
