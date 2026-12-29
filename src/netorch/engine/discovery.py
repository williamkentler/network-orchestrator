"""Vendor-neutral Discovery Aggregator combining ClientSource & DiscoverySource plugins."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from ..models import SiteBundle
from ..plugins import DiscoveryFact, DiscoverySource, ObservedClient
from ..redaction import redact_data

# Compact IEEE OUI prefix table (uppercase XX:XX:XX -> (vendor_name, likely_category))
OUI_VENDORS: dict[str, tuple[str, str]] = {
    "74:FE:CE": ("TP-Link", "network"),
    "3C:64:CF": ("TP-Link", "network"),
    "DC:62:79": ("TP-Link", "network"),
    "98:25:4A": ("TP-Link", "network"),
    "50:C7:BF": ("TP-Link", "network"),
    "B0:95:75": ("TP-Link", "network"),
    "E8:48:B8": ("TP-Link", "network"),
    "C0:06:C3": ("TP-Link", "network"),
    "3C:37:86": ("Netgear", "network"),
    "A4:2B:8C": ("Netgear", "network"),
    "28:C6:8E": ("Netgear", "network"),
    "C4:04:15": ("Netgear", "network"),
    "E0:46:9A": ("Netgear", "network"),
    "78:8A:20": ("Ubiquiti", "network"),
    "FC:EC:DA": ("Ubiquiti", "network"),
    "24:5A:4C": ("Ubiquiti", "network"),
    "74:AC:B9": ("Ubiquiti", "network"),
    "48:A9:8A": ("MikroTik", "network"),
    "DC:2C:6E": ("MikroTik", "network"),
    "C4:AD:34": ("MikroTik", "network"),
    "D8:3A:DD": ("Raspberry Pi", "compute"),
    "DC:A6:32": ("Raspberry Pi", "compute"),
    "E4:5F:01": ("Raspberry Pi", "compute"),
    "B8:27:EB": ("Raspberry Pi", "compute"),
    "2C:CF:67": ("Raspberry Pi", "compute"),
    "BC:30:D9": ("Technicolor / ISP Gateway", "gateway"),
    "A4:91:B1": ("Technicolor / ISP Gateway", "gateway"),
    "E0:B9:E5": ("Technicolor / ISP Gateway", "gateway"),
    "7C:03:D8": ("Sagemcom / ISP Gateway", "gateway"),
    "3C:A6:2F": ("AVM FRITZ!Box", "gateway"),
    "54:C4:15": ("Hikvision", "camera_iot"),
    "C0:56:E3": ("Hikvision", "camera_iot"),
    "BC:AD:28": ("Hikvision", "camera_iot"),
    "C4:DB:AD": ("Ring", "camera_iot"),
    "34:3E:A4": ("Ring", "camera_iot"),
    "B0:09:DA": ("Ring", "camera_iot"),
    "00:1D:C1": ("Audinate (Dante)", "av"),
    "7C:2E:0D": ("Blackmagic Design", "av"),
    "00:0A:92": ("PreSonus", "av"),
    "00:15:C5": ("Dell", "compute"),
    "18:C0:4D": ("Gigabyte", "compute"),
    "74:56:3C": ("Gigabyte", "compute"),
    "4C:CC:6A": ("MSI", "compute"),
    "00:E0:4C": ("Realtek", "compute"),
    "8C:52:19": ("Sharp / Consumer Electronics", "endpoint"),
}


class DiscoveredDevice(BaseModel):
    """Unified discovery record correlated across all ClientSource & DiscoverySource plugins."""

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
    if norm[1] in ("2", "6", "A", "E"):
        return ("Randomized / Private MAC (Mobile/Laptop)", "client_random_mac")
    return ("Unknown", "unknown")


class DiscoveryEngine:
    """Correlates normalized ObservedClient records and plugin DiscoveryFacts."""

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
        clients: list[ObservedClient] | list[dict[str, Any]],
        *,
        discovery_sources: list[DiscoverySource] | None = None,
        probe_banners: bool = True,
    ) -> list[DiscoveredDevice]:
        by_mac_role, by_ip_role = self._modeled_lookups()
        merged: dict[str, DiscoveredDevice] = {}

        # 1. Ingest normalized clients from all ClientSource plugins
        for item in clients:
            if isinstance(item, ObservedClient):
                c = item
            else:
                mac_raw = normalize_mac(str(item.get("mac") or item.get("mac_address") or ""))
                if not mac_raw:
                    continue
                c = ObservedClient(
                    mac_address=mac_raw,
                    ip_address=str(item.get("ip") or item.get("ip_address") or "") or None,
                    name=str(item.get("name") or "") or None,
                    switch_name=str(item.get("switch_name") or "") or None,
                    port=item.get("port"),
                    ap_name=str(item.get("ap_name") or "") or None,
                    ssid=str(item.get("ssid") or "") or None,
                    vlan_id=item.get("vid") or item.get("vlan_id"),
                    uptime_seconds=item.get("uptime_seconds"),
                    source_plugin=str(item.get("source_plugin") or "client_source"),
                )

            mac = normalize_mac(c.mac_address)
            if not mac:
                continue
            vendor, cat = lookup_oui(mac)
            role_id = by_mac_role.get(mac) or (by_ip_role.get(c.ip_address) if c.ip_address else None)
            merged[mac] = DiscoveredDevice(
                mac_address=mac,
                ip_address=c.ip_address,
                hostname=c.name,
                vendor=vendor,
                likely_category=cat,
                modeled_role_id=role_id,
                is_modeled=role_id is not None,
                sources=[f"clients:{c.source_plugin}"],
                switch_name=c.switch_name,
                switch_port=c.port,
                ap_name=c.ap_name,
                ssid=c.ssid,
                vlan_id=c.vlan_id,
                uptime_seconds=c.uptime_seconds,
            )

        # 2. Collect facts from all registered DiscoverySource plugins
        known_unmodeled_ips = [
            (d.mac_address, d.ip_address)
            for d in merged.values()
            if not d.is_modeled and d.ip_address is not None
        ]
        all_facts: list[DiscoveryFact] = []
        for source_plugin in discovery_sources or []:
            facts = await source_plugin.collect_facts(
                known_ips_to_probe=known_unmodeled_ips,
                probe_banners=probe_banners,
            )
            all_facts.extend(facts)

        for fact in all_facts:
            mac = normalize_mac(fact.mac_address)
            if not mac:
                continue
            if mac in merged:
                rec = merged[mac]
                if not rec.ip_address and fact.ip_address:
                    rec.ip_address = fact.ip_address
                if not rec.hostname and fact.hostname:
                    rec.hostname = fact.hostname
                if fact.arp_state:
                    rec.arp_state = fact.arp_state
                if fact.http_title:
                    rec.http_title = fact.http_title
                if fact.http_server:
                    rec.http_server = fact.http_server
                if fact.snmp_sys_descr:
                    rec.snmp_sys_descr = fact.snmp_sys_descr
                if fact.open_ports:
                    rec.open_ports = sorted(set(rec.open_ports + fact.open_ports))
                if fact.source_name not in rec.sources:
                    rec.sources.append(fact.source_name)
                if not rec.is_modeled and rec.ip_address and rec.ip_address in by_ip_role:
                    rec.modeled_role_id = by_ip_role[rec.ip_address]
                    rec.is_modeled = True
            else:
                vendor, cat = lookup_oui(mac)
                role_id = by_mac_role.get(mac) or (
                    by_ip_role.get(fact.ip_address) if fact.ip_address else None
                )
                merged[mac] = DiscoveredDevice(
                    mac_address=mac,
                    ip_address=fact.ip_address,
                    hostname=fact.hostname,
                    vendor=vendor,
                    likely_category=cat,
                    modeled_role_id=role_id,
                    is_modeled=role_id is not None,
                    sources=[fact.source_name],
                    arp_state=fact.arp_state,
                    http_title=fact.http_title,
                    http_server=fact.http_server,
                    snmp_sys_descr=fact.snmp_sys_descr,
                    open_ports=fact.open_ports,
                )

        results = sorted(
            merged.values(),
            key=lambda d: (d.is_modeled, d.switch_name or "zzz", d.switch_port or 999, d.mac_address),
        )
        self.last_results = [
            DiscoveredDevice.model_validate(redact_data(r.model_dump())) for r in results
        ]
        return self.last_results
