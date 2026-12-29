"""Capability & Bottleneck Surfacing Engine + Directed Topology Graph.

Uses canonical ``CapabilityKey`` constants, honest worst-assurance propagation, and
never reports false ``ready`` + ``VERIFIED`` when no devices are in scope or capabilities
are unprobed.
"""

from __future__ import annotations

from collections import deque

from ..models import (
    AssuranceLevel,
    BottleneckFinding,
    CapabilityKey,
    CapabilityProfile,
    CriticalGoalSpec,
    DeviceRole,
    DeviceSpec,
    LinkMedium,
    LinkSpec,
    SiteBundle,
    WhatIfUpgrade,
)

FRAGILE_MEDIA = {LinkMedium.POWERLINE, LinkMedium.LEGACY_CAT5}


class TopologyGraph:
    """Directed uplink + power dependency graph for root-cause and impact analysis."""

    def __init__(self, bundle: SiteBundle) -> None:
        self.bundle = bundle
        self.devices: dict[str, DeviceSpec] = bundle.device_map()
        self.children_by_upstream: dict[str, list[str]] = {}
        self.upstream_by_child: dict[str, list[str]] = {}
        self.power_source_by_device: dict[str, str] = {}
        self.poe_parent_by_device: dict[str, str] = {}

        for link in bundle.topology.links:
            self.children_by_upstream.setdefault(link.upstream, []).append(link.downstream)
            self.upstream_by_child.setdefault(link.downstream, []).append(link.upstream)

        for plink in bundle.topology.power_links:
            self.power_source_by_device[plink.device] = plink.powered_by
            if plink.poe_from:
                self.poe_parent_by_device[plink.device] = plink.poe_from

    def upstream_of(self, role_id: str) -> list[str]:
        return sorted(self.upstream_by_child.get(role_id, []))

    def downstream_of(self, role_id: str) -> list[str]:
        visited: set[str] = set()
        queue: deque[str] = deque(self.children_by_upstream.get(role_id, []))
        while queue:
            cur = queue.popleft()
            if cur in visited or cur == role_id:
                continue
            visited.add(cur)
            queue.extend(self.children_by_upstream.get(cur, []))
        return sorted(visited)

    def find_root_cause_down(self, role_id: str, down_roles: set[str]) -> str:
        """Walk all upstream ancestors (even across passive/unmanaged nodes) to find highest down node."""
        visited: set[str] = {role_id}
        queue: deque[tuple[str, int]] = deque([(role_id, 0)])
        highest_down = role_id
        max_depth = 0

        while queue:
            cur, depth = queue.popleft()
            if cur in down_roles and depth > max_depth:
                highest_down = cur
                max_depth = depth
            for up in self.upstream_by_child.get(cur, []):
                if up not in visited:
                    visited.add(up)
                    queue.append((up, depth + 1))

        return highest_down

    def is_ups_protected(self, role_id: str) -> bool:
        visited: set[str] = set()
        cur = role_id
        while cur and cur not in visited:
            visited.add(cur)
            poe_src = self.poe_parent_by_device.get(cur)
            if poe_src:
                cur = poe_src
                continue
            pwr = self.power_source_by_device.get(cur)
            if not pwr or pwr == "mains":
                return False
            src_dev = self.devices.get(pwr)
            if src_dev and src_dev.role == DeviceRole.UPS:
                return True
            cur = pwr
        return False


class BottleneckEngine:
    """Evaluates site goals against live-probed capabilities and topology."""

    def __init__(self, bundle: SiteBundle) -> None:
        self.bundle = bundle
        self.graph = TopologyGraph(bundle)

    def _effective_profile(
        self, device: DeviceSpec, probed: dict[str, CapabilityProfile]
    ) -> CapabilityProfile:
        if device.identity.role_id in probed:
            return probed[device.identity.role_id]
        return CapabilityProfile(
            role_id=device.identity.role_id,
            driver_name=device.driver.name,
            operating_mode=device.operating_mode,
            capabilities=dict(device.capability_overrides),
        )

    def evaluate(
        self, probed_capabilities: dict[str, CapabilityProfile] | None = None
    ) -> list[BottleneckFinding]:
        probed = probed_capabilities or {}
        findings: list[BottleneckFinding] = []
        for goal in self.bundle.site.goals:
            handler = getattr(self, f"_eval_{goal.goal_type}", None)
            if handler is not None:
                findings.append(handler(goal, probed))
        return findings

    def _scope_devices(self, goal: CriticalGoalSpec) -> list[DeviceSpec]:
        if goal.target_devices:
            return [
                self.graph.devices[rid]
                for rid in goal.target_devices
                if rid in self.graph.devices
            ]
        return [
            d
            for d in self.bundle.topology.devices
            if d.domain in goal.scope_domains or d.domain == "wan"
        ]

    def _scope_links(self, scoped_ids: set[str]) -> list[LinkSpec]:
        return [
            link
            for link in self.bundle.topology.links
            if link.upstream in scoped_ids or link.downstream in scoped_ids
        ]

    @staticmethod
    def _worst_assurance(profiles: list[CapabilityProfile], cap_key: CapabilityKey) -> AssuranceLevel:
        if not profiles:
            return AssuranceLevel.INFERRED
        levels = [p.support_for(cap_key).assurance for p in profiles]
        if AssuranceLevel.BEST_EFFORT in levels:
            return AssuranceLevel.BEST_EFFORT
        if AssuranceLevel.INFERRED in levels:
            return AssuranceLevel.INFERRED
        return AssuranceLevel.VERIFIED

    def _eval_vlan_segmentation(
        self, goal: CriticalGoalSpec, probed: dict[str, CapabilityProfile]
    ) -> BottleneckFinding:
        scoped = self._scope_devices(goal)
        scoped_ids = {d.identity.role_id for d in scoped}
        blockers: list[str] = []
        degraders: list[str] = []
        downstream: set[str] = set()
        notes: list[str] = []
        checked_profiles: list[CapabilityProfile] = []

        for dev in scoped:
            prof = self._effective_profile(dev, probed)
            if dev.role == DeviceRole.GATEWAY and dev.domain in ("it", "wan"):
                checked_profiles.append(prof)
                sup = prof.support_for(CapabilityKey.ROUTING_VLANS)
                if sup.level in ("none", "unknown"):
                    blockers.append(dev.identity.role_id)
                    downstream.update(self.graph.downstream_of(dev.identity.role_id))
                    notes.append(
                        f"{dev.identity.display_name} ({dev.identity.role_id}) lacks 802.1Q VLAN routing"
                    )
            elif dev.role == DeviceRole.UNMANAGED_SWITCH:
                degraders.append(dev.identity.role_id)
                downstream.update(self.graph.downstream_of(dev.identity.role_id))
                notes.append(
                    f"{dev.identity.display_name} ({dev.identity.role_id}) is unmanaged and cannot enforce VLAN isolation"
                )
            elif dev.role in (DeviceRole.CORE_SWITCH, DeviceRole.EDGE_SWITCH):
                sup = prof.support_for(CapabilityKey.VLAN_8021Q)
                if sup.level == "none":
                    degraders.append(dev.identity.role_id)
                    downstream.update(self.graph.downstream_of(dev.identity.role_id))
                    notes.append(
                        f"{dev.identity.display_name} ({dev.identity.role_id}) lacks 802.1Q VLAN tagging"
                    )

        for link in self._scope_links(scoped_ids):
            if not link.vlan_transparent:
                degraders.append(link.downstream)
                downstream.update(self.graph.downstream_of(link.downstream))
                notes.append(f"Link '{link.link_id}' ({link.medium}) is not VLAN-transparent")

        limiting = sorted(set(blockers + degraders))
        assurance = self._worst_assurance(checked_profiles, CapabilityKey.ROUTING_VLANS)
        if blockers:
            primary = blockers[0]
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="blocked",
                assurance=assurance,
                limiting_devices=limiting,
                affected_downstream=sorted(downstream),
                plain_english_reason="; ".join(notes) + ".",
                manual_workaround="Until the gateway is replaced, isolate critical segments physically rather than relying on gateway-routed VLANs.",
                what_if_upgrade=WhatIfUpgrade(
                    target_role_id=primary,
                    action=f"Replace or bridge '{primary}' behind a managed VLAN-capable gateway",
                    unlocks=[
                        "Site-wide 802.1Q VLAN routing (Management, Staff, Guest, IoT)",
                        "Guest client isolation & bandwidth caps",
                        "Automated DHCP scope management per VLAN",
                    ],
                ),
            )
        if degraders:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="degraded",
                assurance=assurance,
                limiting_devices=limiting,
                affected_downstream=sorted(downstream),
                plain_english_reason="Core gateway supports VLANs, but downstream devices degrade isolation: "
                + "; ".join(notes)
                + ".",
                what_if_upgrade=WhatIfUpgrade(
                    target_role_id=degraders[0],
                    action=f"Replace unmanaged/non-VLAN node '{degraders[0]}' with a managed switch",
                    unlocks=["End-to-end 802.1Q VLAN tagging on downstream ports"],
                ),
            )
        if not checked_profiles:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="degraded",
                assurance=AssuranceLevel.INFERRED,
                plain_english_reason="No in-scope gateway found to verify 802.1Q VLAN routing.",
            )
        return BottleneckFinding(
            goal_id=goal.goal_id,
            goal_title=goal.title,
            status="ready",
            assurance=assurance,
            plain_english_reason="All in-scope gateways, switches, and links support 802.1Q VLAN segmentation.",
        )

    def _eval_wan_qos(
        self, goal: CriticalGoalSpec, probed: dict[str, CapabilityProfile]
    ) -> BottleneckFinding:
        scoped = self._scope_devices(goal)
        gateways = [d for d in scoped if d.role == DeviceRole.GATEWAY]
        if not gateways:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="degraded",
                assurance=AssuranceLevel.INFERRED,
                plain_english_reason="No gateway modeled in scope to verify upload QoS.",
            )

        profiles = [self._effective_profile(gw, probed) for gw in gateways]
        assurance = self._worst_assurance(profiles, CapabilityKey.QOS_UPLOAD_SHAPING)
        blockers: list[str] = []
        notes: list[str] = []
        downstream: set[str] = set()

        for gw, prof in zip(gateways, profiles, strict=True):
            sup = prof.support_for(CapabilityKey.QOS_UPLOAD_SHAPING)
            if sup.level in ("none", "unknown"):
                blockers.append(gw.identity.role_id)
                downstream.update(self.graph.downstream_of(gw.identity.role_id))
                extra = f" ({sup.note})" if sup.note else ""
                notes.append(
                    f"{gw.identity.display_name} ({gw.identity.role_id}) lacks upload QoS/shaping{extra}"
                )

        if blockers:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="blocked",
                assurance=assurance,
                limiting_devices=blockers,
                affected_downstream=sorted(downstream),
                plain_english_reason="; ".join(notes) + ".",
                manual_workaround="Keep mission-critical uploads on a separate WAN or manually pause heavy client uploads during live events.",
                what_if_upgrade=WhatIfUpgrade(
                    target_role_id=blockers[0],
                    action=f"Replace '{blockers[0]}' with a managed QoS-capable gateway",
                    unlocks=[
                        "Guaranteed upload reservation for livestreaming, cloud audio, and remote admin sessions",
                        "Elimination of loaded-latency bufferbloat from guest/congregation Wi-Fi",
                    ],
                ),
            )
        return BottleneckFinding(
            goal_id=goal.goal_id,
            goal_title=goal.title,
            status="ready",
            assurance=assurance,
            plain_english_reason="In-scope gateways support upload QoS / bandwidth reservation.",
        )

    def _eval_power_resilience(
        self, goal: CriticalGoalSpec, probed: dict[str, CapabilityProfile]
    ) -> BottleneckFinding:
        critical_roles = {
            DeviceRole.GATEWAY,
            DeviceRole.WAN_MODEM,
            DeviceRole.CORE_SWITCH,
            DeviceRole.CONTROLLER,
            DeviceRole.INTER_BUILDING_LINK,
        }
        scoped = self._scope_devices(goal)
        scoped_ids = {d.identity.role_id for d in scoped}
        unprotected: list[str] = []
        powerline_notes: list[str] = []
        downstream: set[str] = set()

        for dev in scoped:
            if dev.location == "external":
                continue
            is_critical = dev.role in critical_roles or bool(dev.critical_tags)
            if not is_critical:
                continue
            if not self.graph.is_ups_protected(dev.identity.role_id):
                unprotected.append(dev.identity.role_id)
                downstream.update(self.graph.downstream_of(dev.identity.role_id))

        for link in self._scope_links(scoped_ids):
            if link.medium == LinkMedium.POWERLINE:
                powerline_notes.append(
                    f"Link '{link.link_id}' uses mains Powerline adapters (drops on power glitches and CANNOT sit behind a UPS)"
                )
                downstream.update(self.graph.downstream_of(link.downstream))

        if unprotected or powerline_notes:
            reasons = []
            if powerline_notes:
                reasons.extend(powerline_notes)
            if unprotected:
                reasons.append(
                    f"{len(unprotected)} critical device(s) have no UPS protection: {', '.join(unprotected)}"
                )
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="blocked" if len(unprotected) >= 2 or powerline_notes else "degraded",
                assurance=AssuranceLevel.INFERRED,
                limiting_devices=sorted(set(unprotected)),
                affected_downstream=sorted(downstream),
                plain_english_reason="; ".join(reasons) + ".",
                what_if_upgrade=WhatIfUpgrade(
                    target_role_id=unprotected[0] if unprotected else "power-spine",
                    action="Remove Powerline adapters and place core gateway, controller, and spine switches on line-interactive UPS units (with USB/NUT telemetry on core UPS)",
                    unlocks=[
                        "Ride-through across mains power glitches without site segmentation",
                        "Instant mains-loss telemetry and early-warning alerts via NUT",
                    ],
                ),
            )
        return BottleneckFinding(
            goal_id=goal.goal_id,
            goal_title=goal.title,
            status="ready",
            assurance=AssuranceLevel.INFERRED,
            plain_english_reason="All critical core devices are UPS-protected with no mains-dependent Powerline links.",
        )

    def _eval_backbone_reliability(
        self, goal: CriticalGoalSpec, probed: dict[str, CapabilityProfile]
    ) -> BottleneckFinding:
        scoped_ids = {d.identity.role_id for d in self._scope_devices(goal)}
        fragile_links = [l for l in self._scope_links(scoped_ids) if l.medium in FRAGILE_MEDIA]
        if not fragile_links:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="ready",
                assurance=AssuranceLevel.INFERRED,
                plain_english_reason="All modeled backbone links use structured cabling, fibre, or dedicated wireless bridges.",
            )

        limiting: list[str] = []
        downstream: set[str] = set()
        details: list[str] = []
        for link in fragile_links:
            limiting.append(link.downstream)
            downstream.add(link.downstream)
            downstream.update(self.graph.downstream_of(link.downstream))
            details.append(
                f"Link '{link.link_id}' ({link.upstream} -> {link.downstream}) uses {link.medium}"
                + (f" [{link.notes}]" if link.notes else "")
            )

        return BottleneckFinding(
            goal_id=goal.goal_id,
            goal_title=goal.title,
            status="blocked",
            assurance=AssuranceLevel.INFERRED,
            limiting_devices=sorted(set(limiting)),
            affected_downstream=sorted(downstream),
            plain_english_reason="; ".join(details)
            + f". A drop here segments {len(downstream)} downstream device(s).",
            what_if_upgrade=WhatIfUpgrade(
                target_role_id=fragile_links[0].link_id,
                action="Replace Powerline / legacy cable backbone with structured Cat6 inside building and OS2 single-mode fibre between buildings (into switch SFP ports)",
                unlocks=[
                    "Eliminates inter-building segmentation during power glitches",
                    "Removes electrical ground-loop risk and unlocks 1G/10G+ expansion",
                ],
            ),
        )

    def _eval_automated_dhcp(
        self, goal: CriticalGoalSpec, probed: dict[str, CapabilityProfile]
    ) -> BottleneckFinding:
        scoped = self._scope_devices(goal)
        gateways = [d for d in scoped if d.role == DeviceRole.GATEWAY]
        if not gateways:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="degraded",
                assurance=AssuranceLevel.INFERRED,
                plain_english_reason="No gateway modeled in scope to verify automated DHCP.",
            )
        profiles = [self._effective_profile(gw, probed) for gw in gateways]
        assurance = self._worst_assurance(profiles, CapabilityKey.DHCP_SERVER)
        blockers: list[str] = []
        notes: list[str] = []

        for gw, prof in zip(gateways, profiles, strict=True):
            sup = prof.support_for(CapabilityKey.DHCP_SERVER)
            if sup.level in ("none", "read_only", "unknown"):
                blockers.append(gw.identity.role_id)
                notes.append(
                    f"{gw.identity.display_name} ({gw.identity.role_id}) does not expose a safe automated DHCP API"
                    + (f" ({sup.note})" if sup.note else "")
                )

        if blockers:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="blocked",
                assurance=assurance,
                limiting_devices=blockers,
                plain_english_reason="; ".join(notes) + ".",
                manual_workaround="Use guided manual DHCP checklist on the gateway web UI, or disable gateway DHCP and offload DHCP to a managed router/server.",
                what_if_upgrade=WhatIfUpgrade(
                    target_role_id=blockers[0],
                    action=f"Bridge '{blockers[0]}' and delegate DHCP to a Tier-1 managed gateway",
                    unlocks=["Automated static DHCP reservations & per-VLAN DHCP scopes"],
                ),
            )
        return BottleneckFinding(
            goal_id=goal.goal_id,
            goal_title=goal.title,
            status="ready",
            assurance=assurance,
            plain_english_reason="Active gateway exposes a Tier-1 DHCP automation API.",
        )

    def _eval_cross_provider_ssid(
        self, goal: CriticalGoalSpec, probed: dict[str, CapabilityProfile]
    ) -> BottleneckFinding:
        scoped = self._scope_devices(goal)
        wifi_devices = [
            d
            for d in scoped
            if d.role == DeviceRole.ACCESS_POINT
            or (
                d.role == DeviceRole.GATEWAY
                and (
                    d.operating_mode == "router_with_ap"
                    or self._effective_profile(d, probed).support_for(CapabilityKey.WLAN_MULTI_SSID).level
                    != "unknown"
                )
            )
        ]
        if not wifi_devices:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="degraded",
                assurance=AssuranceLevel.INFERRED,
                plain_english_reason="No Wi-Fi access points modeled in scope.",
            )

        profiles = [self._effective_profile(dev, probed) for dev in wifi_devices]
        assurance = self._worst_assurance(profiles, CapabilityKey.WLAN_MULTI_SSID)
        blockers: list[str] = []
        providers: set[str] = set()
        notes: list[str] = []

        for dev, prof in zip(wifi_devices, profiles, strict=True):
            providers.add(dev.managed_by or dev.driver.name)
            sup = prof.support_for(CapabilityKey.WLAN_MULTI_SSID)
            if sup.level in ("none", "read_only", "unknown"):
                blockers.append(dev.identity.role_id)
                notes.append(
                    f"{dev.identity.display_name} ({dev.identity.role_id}) cannot participate in centrally managed SSIDs"
                )

        if blockers:
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="degraded",
                assurance=assurance,
                limiting_devices=blockers,
                plain_english_reason="; ".join(notes) + ".",
                manual_workaround="Disable built-in Wi-Fi on consumer/legacy routers so all clients associate through managed APs.",
                what_if_upgrade=WhatIfUpgrade(
                    target_role_id=blockers[0],
                    action=f"Disable built-in AP on '{blockers[0]}' and cover the zone with a managed AP",
                    unlocks=["Unified site-wide SSID provisioning and seamless client roaming"],
                ),
            )
        roaming_note = (
            " (Note: 802.11r fast roaming coordinates within each controller domain, not across different vendors.)"
            if len(providers) > 1
            else ""
        )
        return BottleneckFinding(
            goal_id=goal.goal_id,
            goal_title=goal.title,
            status="ready",
            assurance=assurance,
            plain_english_reason=f"All {len(wifi_devices)} Wi-Fi device(s) support centrally managed SSIDs.{roaming_note}",
        )

    def _eval_wan_failover(
        self, goal: CriticalGoalSpec, probed: dict[str, CapabilityProfile]
    ) -> BottleneckFinding:
        scoped = self._scope_devices(goal)
        gateways = [d for d in scoped if d.role == DeviceRole.GATEWAY]
        profiles = [self._effective_profile(gw, probed) for gw in gateways]
        assurance = self._worst_assurance(profiles, CapabilityKey.WAN_MULTI_WAN_FAILOVER)
        has_verified_failover = any(
            p.support_for(CapabilityKey.WAN_MULTI_WAN_FAILOVER).level == "full" for p in profiles
        )
        if not has_verified_failover:
            target = gateways[0].identity.role_id if gateways else "wan-gateway"
            return BottleneckFinding(
                goal_id=goal.goal_id,
                goal_title=goal.title,
                status="blocked",
                assurance=assurance,
                limiting_devices=[g.identity.role_id for g in gateways],
                plain_english_reason="No gateway with verified, carrier-diverse Multi-WAN / 4G failover is active.",
                what_if_upgrade=WhatIfUpgrade(
                    target_role_id=target,
                    action="Deploy a Multi-WAN gateway with a dedicated 4G/5G bridge modem on a diverse cellular carrier",
                    unlocks=[
                        "Automatic WAN failover across ISP/street outages",
                        "Out-of-band alerting & remote overlay access when primary broadband drops",
                    ],
                ),
            )
        return BottleneckFinding(
            goal_id=goal.goal_id,
            goal_title=goal.title,
            status="ready",
            assurance=assurance,
            plain_english_reason="Multi-WAN failover capability is verified on the site gateway.",
        )
