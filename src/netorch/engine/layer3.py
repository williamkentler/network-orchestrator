"""Vendor-neutral Layer 3 (Subnets, VLANs & Routing) topology synthesizer.

Combines:
1. Optional declarative ``TopologySpec.networks`` (authoritative names, CIDRs, VLAN IDs,
   internet posture, and explicit inter-VLAN routing rules).
2. Live runtime observations from any plugin (e.g., router ``lan_ip``/``wan_ip``,
   modeled device ``management_ip``, and merged ``ObservedClient`` IPs/VLANs) to
   automatically place devices and active clients into their Layer 3 segments and
   detect multi-homed / cross-subnet nodes.
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime

from ..api.schemas import (
    Layer3ClientSummary,
    Layer3MemberNode,
    Layer3NetworkView,
    Layer3RouteEdge,
    Layer3SsidView,
    Layer3TopologyResponse,
)
from ..models import (
    DeviceObservation,
    DeviceRole,
    DeviceSpec,
    NetworkSegmentSpec,
    SiteBundle,
)
from ..plugins import ObservedClient, ObservedSsid


def _parse_ipv4(ip_str: str | None) -> ipaddress.IPv4Address | None:
    if not ip_str:
        return None
    try:
        ip = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return None
    return ip if isinstance(ip, ipaddress.IPv4Address) else None


def _slash24_for(ip: ipaddress.IPv4Address) -> str:
    return str(ipaddress.ip_network(f"{ip}/24", strict=False))


def _is_private_ipv4(ip: ipaddress.IPv4Address) -> bool:
    return ip.is_private and not ip.is_loopback and not ip.is_link_local


def build_layer3_topology(
    bundle: SiteBundle,
    observations: dict[str, DeviceObservation],
    clients: list[ObservedClient],
    ssids: list[ObservedSsid] | None = None,
    *,
    revision: int = 0,
) -> Layer3TopologyResponse:
    """Project physical devices, live observations, and active clients onto a Layer 3 graph."""
    devices_by_id: dict[str, DeviceSpec] = bundle.device_map()
    mac_to_role: dict[str, str] = {}
    for dev in bundle.topology.devices:
        if dev.identity.hardware.mac_address:
            mac_to_role[dev.identity.hardware.mac_address] = dev.identity.role_id

    # 1. Seed segments from explicit topology.networks
    segments: dict[str, Layer3NetworkView] = {}
    cidr_map: dict[ipaddress.IPv4Network, str] = {}
    vlan_to_net: dict[int, str] = {}
    declared_specs: dict[str, NetworkSegmentSpec] = {}

    for spec in bundle.topology.networks:
        declared_specs[spec.network_id] = spec
        segments[spec.network_id] = Layer3NetworkView(
            network_id=spec.network_id,
            name=spec.name,
            cidr=spec.cidr,
            vlan_id=spec.vlan_id,
            domain=spec.domain,
            internet_access=spec.internet_access,
            gateway_role_id=spec.gateway_role_id,
            gateway_ip=spec.gateway_ip,
            dhcp_role_id=spec.dhcp_role_id,
            inferred=False,
            notes=spec.notes,
        )
        if spec.cidr:
            try:
                net = ipaddress.ip_network(spec.cidr, strict=False)
                if isinstance(net, ipaddress.IPv4Network):
                    cidr_map[net] = spec.network_id
            except ValueError:
                pass
        if spec.vlan_id is not None:
            vlan_to_net[spec.vlan_id] = spec.network_id

    def _match_cidr(ip: ipaddress.IPv4Address) -> str | None:
        # Prefer longest prefix match among known CIDRs
        best_id: str | None = None
        best_prefix = -1
        for net, nid in cidr_map.items():
            if ip in net and net.prefixlen > best_prefix:
                best_id = nid
                best_prefix = net.prefixlen
        return best_id

    def _ensure_inferred_subnet(
        ip: ipaddress.IPv4Address,
        *,
        domain: str = "it",
        gateway_role_id: str | None = None,
        gateway_ip: str | None = None,
        vlan_id: int | None = None,
    ) -> str:
        existing = _match_cidr(ip)
        if existing:
            return existing
        cidr_str = _slash24_for(ip)
        net = ipaddress.ip_network(cidr_str, strict=False)
        nid = f"inferred-{str(net.network_address).replace('.', '-')}"
        if nid not in segments:
            segments[nid] = Layer3NetworkView(
                network_id=nid,
                name=f"Inferred Subnet {cidr_str}",
                cidr=cidr_str,
                vlan_id=vlan_id,
                domain=domain if domain in ("it", "av_conventional", "av_milan", "wan", "power") else "it",  # type: ignore[arg-type]
                internet_access="routed",
                gateway_role_id=gateway_role_id,
                gateway_ip=gateway_ip,
                dhcp_role_id=gateway_role_id,
                inferred=True,
            )
            cidr_map[net] = nid  # type: ignore[index]
        return nid

    # 2. Collect all (role_id, ip, interface_label) memberships across modeled devices
    #    (supports multi-homed routers/PCs via management_ip + observed lan_ip/wan_ip + client MAC matches!)
    members_by_net: dict[str, dict[str, Layer3MemberNode]] = {nid: {} for nid in segments}
    roles_networks: dict[str, set[str]] = {}

    def _add_member(
        nid: str,
        dev: DeviceSpec,
        *,
        ip_address: str | None = None,
        interface_label: str | None = None,
    ) -> None:
        seg = segments[nid]
        rid = dev.identity.role_id
        obs = observations.get(rid)
        status = obs.status if obs else "unknown"
        bucket = members_by_net.setdefault(nid, {})
        existing = bucket.get(rid)
        if existing is not None:
            # Prefer concrete IP / gateway label if newly discovered
            if ip_address and not existing.ip_address:
                existing.ip_address = ip_address
            if interface_label and not existing.interface_label:
                existing.interface_label = interface_label
            return
        bucket[rid] = Layer3MemberNode(
            role_id=rid,
            display_name=dev.identity.display_name,
            role=dev.role,
            ip_address=ip_address,
            status=status,
            is_gateway=(seg.gateway_role_id == rid),
            is_dhcp=(seg.dhcp_role_id == rid),
            interface_label=interface_label,
        )
        roles_networks.setdefault(rid, set()).add(nid)

    # First pass: infer subnets from observed router LAN IPs and device management IPs
    for dev in bundle.topology.devices:
        rid = dev.identity.role_id
        obs = observations.get(rid)

        if obs and isinstance(obs.metrics, dict):
            lan_ip = _parse_ipv4(str(obs.metrics.get("lan_ip") or ""))
            if lan_ip and _is_private_ipv4(lan_ip):
                nid = _ensure_inferred_subnet(
                    lan_ip,
                    domain=dev.domain,
                    gateway_role_id=rid,
                    gateway_ip=str(lan_ip),
                )
                if not segments[nid].gateway_role_id:
                    segments[nid].gateway_role_id = rid
                    segments[nid].gateway_ip = str(lan_ip)
                _add_member(nid, dev, ip_address=str(lan_ip), interface_label="LAN")

            wan_ip = _parse_ipv4(str(obs.metrics.get("wan_ip") or ""))
            if wan_ip and _is_private_ipv4(wan_ip):
                nid = _ensure_inferred_subnet(wan_ip, domain="it")
                _add_member(nid, dev, ip_address=str(wan_ip), interface_label="WAN")

        mgmt_ip = _parse_ipv4(dev.management_ip)
        if mgmt_ip and _is_private_ipv4(mgmt_ip):
            gw_id = rid if dev.role == DeviceRole.GATEWAY else None
            nid = _ensure_inferred_subnet(
                mgmt_ip,
                domain=dev.domain,
                gateway_role_id=gw_id,
                gateway_ip=str(mgmt_ip) if gw_id else None,
            )
            if dev.role == DeviceRole.GATEWAY and not segments[nid].gateway_role_id:
                segments[nid].gateway_role_id = rid
                segments[nid].gateway_ip = str(mgmt_ip)
                segments[nid].dhcp_role_id = rid
            _add_member(nid, dev, ip_address=str(mgmt_ip))

    # Attach explicitly declared member_roles and gateway_role_id / dhcp_role_id
    for nid, spec in declared_specs.items():
        for special_rid, lbl in (
            (spec.gateway_role_id, "Gateway"),
            (spec.dhcp_role_id, "DHCP"),
        ):
            if special_rid and special_rid in devices_by_id:
                dev = devices_by_id[special_rid]
                ip_for_seg = spec.gateway_ip if special_rid == spec.gateway_role_id else None
                _add_member(nid, dev, ip_address=ip_for_seg, interface_label=lbl)
        for m_rid in spec.member_roles:
            if m_rid in devices_by_id:
                _add_member(nid, devices_by_id[m_rid])

    # Auto-add L2-only isolated domains (e.g. av_milan) if not explicitly declared
    for dev in bundle.topology.devices:
        rid = dev.identity.role_id
        if rid in roles_networks or dev.location == "external" or dev.domain == "power":
            continue
        if dev.domain == "av_milan":
            nid = "inferred-milan-avb"
            if nid not in segments:
                segments[nid] = Layer3NetworkView(
                    network_id=nid,
                    name="Isolated Milan / AVB Fabric (L2 Only)",
                    domain="av_milan",
                    internet_access="l2_only",
                    inferred=True,
                )
            _add_member(nid, dev)

    # 3. Assign active observed clients to their L3 subnet / VLAN (and detect dual-homed modeled PCs!)
    clients_by_net: dict[str, list[Layer3ClientSummary]] = {nid: [] for nid in segments}
    seen_client_keys: set[tuple[str, str]] = set()
    name_to_role = {
        dev.identity.display_name.upper(): dev.identity.role_id
        for dev in bundle.topology.devices
    }

    for c in clients:
        c_ip = _parse_ipv4(c.ip_address)
        target_nid: str | None = None
        if c_ip and _is_private_ipv4(c_ip):
            target_nid = _match_cidr(c_ip) or _ensure_inferred_subnet(c_ip, vlan_id=c.vlan_id)
        elif c.vlan_id is not None and c.vlan_id in vlan_to_net:
            target_nid = vlan_to_net[c.vlan_id]

        if not target_nid:
            continue

        modeled_rid = mac_to_role.get(c.mac_address)
        if modeled_rid is None and c.name:
            modeled_rid = name_to_role.get(c.name.upper())

        # If this client matches a modeled device (e.g. RECORDING-PC's 2nd NIC on VLAN 2!), add it as a member too!
        if modeled_rid and modeled_rid in devices_by_id:
            _add_member(
                target_nid,
                devices_by_id[modeled_rid],
                ip_address=c.ip_address,
                interface_label="2nd NIC" if target_nid not in roles_networks.get(modeled_rid, set()) and roles_networks.get(modeled_rid) else None,
            )

        dedupe_key = (target_nid, c.mac_address)
        if dedupe_key in seen_client_keys:
            continue
        seen_client_keys.add(dedupe_key)
        clients_by_net.setdefault(target_nid, []).append(
            Layer3ClientSummary(
                mac_address=c.mac_address,
                ip_address=c.ip_address,
                name=c.name,
                wireless=c.wireless,
                ssid=c.ssid,
                switch_name=c.switch_name,
                port=c.port,
                vlan_id=c.vlan_id,
                modeled_role_id=modeled_rid,
            )
        )

    # 4. Identify multi-homed roles and finalize network views
    multi_homed = sorted(rid for rid, nets in roles_networks.items() if len(nets) > 1)
    multi_homed_set = set(multi_homed)

    final_networks: list[Layer3NetworkView] = []
    for nid, seg in segments.items():
        members = sorted(
            members_by_net.get(nid, {}).values(),
            key=lambda m: (not m.is_gateway, m.display_name.lower()),
        )
        for m in members:
            if m.role_id in multi_homed_set:
                m.is_multi_homed = True
            if seg.gateway_role_id == m.role_id:
                m.is_gateway = True
            if seg.dhcp_role_id == m.role_id:
                m.is_dhcp = True
        net_clients = sorted(
            clients_by_net.get(nid, []),
            key=lambda c: (c.ip_address or "999", c.mac_address),
        )
        seg.members = members
        seg.clients = net_clients
        seg.client_count = len(net_clients)
        final_networks.append(seg)

    # 5. Build logical Layer 3 route / boundary edges
    routes: list[Layer3RouteEdge] = []
    seen_edges: set[tuple[str, str, str]] = set()

    def _add_route(
        source_id: str,
        target_id: str,
        *,
        via_role_id: str | None = None,
        route_type: str = "routed",
        label: str = "",
    ) -> None:
        key = (source_id, target_id, route_type)
        if key in seen_edges:
            return
        seen_edges.add(key)
        routes.append(
            Layer3RouteEdge(
                edge_id=f"l3-{source_id}-to-{target_id}-{route_type}",
                source_id=source_id,
                target_id=target_id,
                via_role_id=via_role_id,
                route_type=route_type,  # type: ignore[arg-type]
                label=label,
            )
        )

    for seg in final_networks:
        if seg.internet_access in ("routed", "nat") and seg.gateway_role_id:
            gw_name = (
                devices_by_id[seg.gateway_role_id].identity.display_name
                if seg.gateway_role_id in devices_by_id
                else seg.gateway_role_id
            )
            _add_route(
                seg.network_id,
                "internet",
                via_role_id=seg.gateway_role_id,
                route_type="uplink" if seg.internet_access == "routed" else "nat",
                label=f"{'NAT' if seg.internet_access == 'nat' else 'WAN Uplink'} via {gw_name}",
            )
        spec = declared_specs.get(seg.network_id)
        if spec:
            for target_nid in spec.routable_to:
                if target_nid in segments:
                    _add_route(
                        seg.network_id,
                        target_nid,
                        via_role_id=seg.gateway_role_id,
                        route_type="routed",
                        label="Inter-VLAN Routed",
                    )

    # Highlight multi-homed devices spanning two networks (e.g. air-gapped mgmt WAN or dual-homed PC)
    for rid in multi_homed:
        nets = sorted(roles_networks[rid])
        dev = devices_by_id.get(rid)
        if not dev or len(nets) < 2:
            continue
        for i in range(len(nets) - 1):
            a, b = nets[i], nets[i + 1]
            a_seg, b_seg = segments[a], segments[b]
            is_air_gapped = (
                a_seg.internet_access == "air_gapped" or b_seg.internet_access == "air_gapped"
            )
            if dev.role in (DeviceRole.GATEWAY, DeviceRole.ACCESS_POINT) and is_air_gapped:
                _add_route(
                    a,
                    b,
                    via_role_id=rid,
                    route_type="air_gapped",
                    label=f"Air-gapped Mgmt Only ({dev.identity.display_name})",
                )
            else:
                _add_route(
                    a,
                    b,
                    via_role_id=rid,
                    route_type="dual_homed",
                    label=f"Dual-homed: {dev.identity.display_name}",
                )

    # 4b. Synthesize wireless SSIDs (live observed SSIDs + optional declarative SSIDs)
    wifi_clients_by_ssid: dict[str, int] = {}
    for c in clients:
        if c.wireless and c.ssid:
            wifi_clients_by_ssid[c.ssid] = wifi_clients_by_ssid.get(c.ssid, 0) + 1

    def _resolve_ssid_network(
        *,
        explicit_network_id: str | None = None,
        vlan_id: int | None = None,
        broadcast_roles: list[str] | None = None,
    ) -> str | None:
        if explicit_network_id and explicit_network_id in segments:
            return explicit_network_id
        if vlan_id is not None and vlan_id in vlan_to_net:
            return vlan_to_net[vlan_id]
        # Prefer a network where a broadcasting AP/router is the gateway (e.g. DD-WRT LAN 192.168.2.1!)
        for rid in broadcast_roles or []:
            for nid, seg in segments.items():
                if seg.gateway_role_id == rid:
                    return nid
        # Otherwise pick the first network containing a broadcasting AP
        for rid in broadcast_roles or []:
            nets = sorted(roles_networks.get(rid, set()))
            if nets:
                return nets[0]
        # Fallback to VLAN 1 or first IT segment
        if 1 in vlan_to_net:
            return vlan_to_net[1]
        for nid, seg in segments.items():
            if seg.domain == "it":
                return nid
        return None

    merged_ssids: dict[tuple[str, str], Layer3SsidView] = {}

    # Live observed SSIDs from plugins (Omada, DD-WRT, OpenWrt, etc.)
    for obs_s in ssids or []:
        nid = _resolve_ssid_network(
            vlan_id=obs_s.vlan_id,
            broadcast_roles=obs_s.broadcast_role_ids or [obs_s.source_role_id],
        )
        eff_vlan = obs_s.vlan_id
        if eff_vlan is None and nid and nid in segments:
            eff_vlan = segments[nid].vlan_id
        key = (obs_s.ssid, obs_s.provider_plugin)
        merged_ssids[key] = Layer3SsidView(
            ssid=obs_s.ssid,
            network_id=nid,
            vlan_id=eff_vlan,
            provider_plugin=obs_s.provider_plugin,
            broadcast_role_ids=sorted(set(obs_s.broadcast_role_ids)),
            bands=list(obs_s.bands),
            guest_isolated=obs_s.guest_isolated,
            local_access=obs_s.local_access,
            internet_access=obs_s.internet_access,
            security=obs_s.security,
            hidden=obs_s.hidden,
            client_count=wifi_clients_by_ssid.get(obs_s.ssid, 0),
            inferred=False,
        )

    # Declarative SSIDs (e.g. consumer ISP router built-in Wi-Fi that can't be polled)
    observed_ssid_names = {v.ssid for v in merged_ssids.values()}
    for spec_s in bundle.topology.ssids:
        if spec_s.ssid in observed_ssid_names:
            continue
        nid = _resolve_ssid_network(
            explicit_network_id=spec_s.network_id,
            vlan_id=spec_s.vlan_id,
            broadcast_roles=spec_s.broadcast_role_ids,
        )
        eff_vlan = spec_s.vlan_id
        if eff_vlan is None and nid and nid in segments:
            eff_vlan = segments[nid].vlan_id
        merged_ssids[(spec_s.ssid, "declared")] = Layer3SsidView(
            ssid=spec_s.ssid,
            network_id=nid,
            vlan_id=eff_vlan,
            provider_plugin="declared",
            broadcast_role_ids=list(spec_s.broadcast_role_ids),
            bands=list(spec_s.bands),
            guest_isolated=spec_s.guest_isolated,
            local_access=spec_s.local_access,
            internet_access=spec_s.internet_access,
            security=spec_s.security,
            client_count=wifi_clients_by_ssid.get(spec_s.ssid, 0),
            inferred=False,
            notes=spec_s.notes,
        )

    all_ssids = sorted(merged_ssids.values(), key=lambda s: (s.network_id or "zzz", s.ssid.lower()))
    ssids_by_net: dict[str, list[Layer3SsidView]] = {}
    for s in all_ssids:
        if s.network_id:
            ssids_by_net.setdefault(s.network_id, []).append(s)

    for seg in final_networks:
        seg.ssids = ssids_by_net.get(seg.network_id, [])

    return Layer3TopologyResponse(
        generated_at=datetime.now(UTC),
        revision=revision,
        networks=final_networks,
        ssids=all_ssids,
        routes=routes,
        multi_homed_roles=multi_homed,
    )
