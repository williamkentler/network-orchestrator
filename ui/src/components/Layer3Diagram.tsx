import { useMemo, useState } from 'react';
import {
  Globe,
  Layers,
  Lock,
  Moon,
  Network,
  Radio,
  Router,
  ShieldAlert,
  ShieldBan,
  ShieldCheck,
  Sun,
  Wifi,
} from 'lucide-react';
import type {
  Layer3MemberNode,
  Layer3NetworkView,
  Layer3SsidView,
  Layer3TopologyResponse,
} from '../api/client';
import {
  AffinityIcon,
  getSchematicPalette,
  type AffinityIconKind,
  type SchematicTheme,
} from './AffinityIcons';
import { Badge } from './Badge';
import { Card, EmptyState } from './Card';

const STATUS_DOT: Record<string, string> = {
  up: 'bg-emerald-500',
  degraded: 'bg-amber-500',
  down: 'bg-rose-500',
  unknown: 'bg-slate-500',
};

const DOMAIN_ACCENT: Record<
  string,
  { border: string; stroke: string; pill: 'info' | 'warn' | 'accent' | 'neutral' }
> = {
  it: { border: 'border-sky-800/70', stroke: '#38bdf8', pill: 'info' },
  wan: { border: 'border-sky-700/70', stroke: '#38bdf8', pill: 'info' },
  av_conventional: { border: 'border-amber-700/70', stroke: '#f59e0b', pill: 'warn' },
  av_milan: { border: 'border-indigo-700/70', stroke: '#818cf8', pill: 'accent' },
  power: { border: 'border-slate-700', stroke: '#64748b', pill: 'neutral' },
};

function postureLabel(posture: Layer3NetworkView['internet_access']): {
  text: string;
  tone: 'ok' | 'info' | 'warn' | 'accent';
} {
  if (posture === 'routed') return { text: 'Internet Routed', tone: 'ok' };
  if (posture === 'nat') return { text: 'NAT to Internet', tone: 'info' };
  if (posture === 'air_gapped') return { text: 'Air-Gapped (No Internet)', tone: 'warn' };
  return { text: 'L2 Only (No L3 Gateway)', tone: 'accent' };
}

function ssidAccessMeta(s: Layer3SsidView): {
  localText: string;
  localTone: 'ok' | 'warn' | 'err' | 'accent';
  svgSub: string;
  shortTag: string | null;
  kind: 'guest' | 'airgap' | 'lan';
} {
  if (s.guest_isolated || s.local_access === 'guest_isolated') {
    return {
      localText: 'Local LAN Blocked (Guest)',
      localTone: 'err',
      svgSub: 'Internet Only · LAN Blocked',
      shortTag: 'Guest · No LAN',
      kind: 'guest',
    };
  }
  if (s.local_access === 'air_gapped_local_only' || s.internet_access === 'blocked') {
    return {
      localText: 'Local Segment Only',
      localTone: 'warn',
      svgSub: 'Air-Gapped · No Internet',
      shortTag: 'Air-Gapped',
      kind: 'airgap',
    };
  }
  return {
    localText: 'Full LAN Access',
    localTone: 'ok',
    svgSub: 'Full LAN + Internet',
    shortTag: null,
    kind: 'lan',
  };
}

function iconKindForRole(role: string): AffinityIconKind {
  switch (role) {
    case 'gateway':
    case 'wan_modem':
      return 'router';
    case 'access_point':
      return 'ap';
    case 'core_switch':
    case 'access_switch':
      return 'switch';
    case 'av_switch':
      return 'fabric';
    case 'controller':
    case 'server':
      return 'server';
    default:
      return 'workstation';
  }
}

function truncate(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

function splitTwoLines(text: string, maxPerLine = 15): [string, string | null] {
  if (text.length <= maxPerLine) return [text, null];
  const words = text.split(/\s+/);
  if (words.length === 1) return [truncate(text, maxPerLine), null];
  let line1 = '';
  let idx = 0;
  while (idx < words.length) {
    const candidate = line1 ? `${line1} ${words[idx]}` : words[idx];
    if (candidate.length > maxPerLine && line1) break;
    line1 = candidate;
    idx += 1;
  }
  const rest = words.slice(idx).join(' ');
  return [truncate(line1, maxPerLine), rest ? truncate(rest, maxPerLine) : null];
}

// ---------------------------------------------------------------------------
// Data-driven Bus-Line Schematic Layout Engine
// ---------------------------------------------------------------------------

interface SsidBarLayout {
  ssid: Layer3SsidView;
  y: number;
  startX: number;
  endX: number;
  labelX: number;
  labelHalfW: number;
  labelText: string;
  tagText: string | null;
  kind: 'guest' | 'airgap' | 'lan';
}

interface StandaloneApLayout {
  member: Layer3MemberNode;
  cx: number;
  cy: number;
  ssidIndices: number[];
}

interface GatewayComboLayout {
  member: Layer3MemberNode;
  boxX: number;
  boxY: number;
  boxW: number;
  boxH: number;
  hasFirewall: boolean;
  hasDhcp: boolean;
  hasAp: boolean;
  firewallPos?: { cx: number; cy: number };
  dhcpPos?: { cx: number; cy: number };
  apPos?: { cx: number; cy: number };
  routerPos: { cx: number; cy: number };
  cloudPos?: { cx: number; cy: number };
  ssidIndices: number[];
}

interface OtherHostLayout {
  member: Layer3MemberNode;
  cx: number;
  cy: number;
}

interface SubnetRowLayout {
  net: Layer3NetworkView;
  rowIndex: number;
  busY: number;
  busStartX: number;
  busEndX: number;
  cidrCenterX: number;
  cidrHalfW: number;
  cidrLabel: string;
  subLabel: string | null;
  gateway: GatewayComboLayout | null;
  ssids: SsidBarLayout[];
  standaloneAps: StandaloneApLayout[];
  otherHosts: OtherHostLayout[];
  hiddenHostCount: number;
}

interface MultiHomedNodeLayout {
  roleId: string;
  displayName: string;
  role: string;
  status: string;
  cx: number;
  cy: number;
  attachments: {
    rowIndex: number;
    netId: string;
    busY: number;
    ip: string | null;
    interfaceLabel: string | null;
  }[];
}

interface GatewayBridgeLayout {
  roleId: string;
  displayName: string;
  gatewayRowIndex: number;
  targetRowIndex: number;
  fromX: number;
  fromY: number;
  laneX: number;
  toY: number;
  ipLabel: string;
  isAirGapped: boolean;
}

interface L2FabricLayout {
  net: Layer3NetworkView;
  busY: number;
  busStartX: number;
  busEndX: number;
  labelCenterX: number;
  labelHalfW: number;
  members: { member: Layer3MemberNode; cx: number; cy: number }[];
}

interface BusSchematicLayout {
  totalW: number;
  totalH: number;
  rows: SubnetRowLayout[];
  multiHomedNodes: MultiHomedNodeLayout[];
  gatewayBridges: GatewayBridgeLayout[];
  l2Fabrics: L2FabricLayout[];
}

function orderL3Networks(nets: Layer3NetworkView[]): Layer3NetworkView[] {
  if (nets.length <= 1) return nets;
  const remaining = [...nets];
  // Pick primary IT routed subnet first
  remaining.sort((a, b) => {
    const score = (n: Layer3NetworkView) =>
      (n.domain === 'it' ? 100 : 0) +
      (n.cidr ? 40 : 0) +
      (n.internet_access === 'nat' || n.internet_access === 'routed' ? 20 : 0) +
      (n.members?.length ?? 0);
    return score(b) - score(a);
  });

  const ordered: Layer3NetworkView[] = [remaining.shift()!];
  while (remaining.length > 0) {
    const prev = ordered[ordered.length - 1];
    const prevRoles = new Set((prev.members ?? []).map((m) => m.role_id));
    let bestIdx = 0;
    let bestScore = -1;
    remaining.forEach((cand, idx) => {
      const shared = (cand.members ?? []).filter((m) => prevRoles.has(m.role_id)).length;
      const sc = shared * 50 + (cand.cidr ? 20 : 0) + (cand.domain === 'av_conventional' ? 10 : 0);
      if (sc > bestScore) {
        bestScore = sc;
        bestIdx = idx;
      }
    });
    ordered.push(remaining.splice(bestIdx, 1)[0]);
  }
  return ordered;
}

function buildBusSchematicLayout(
  data: Layer3TopologyResponse,
  showAllDevices: boolean,
): BusSchematicLayout {
  const allNets = data.networks ?? [];
  const l3Nets = orderL3Networks(allNets.filter((n) => n.internet_access !== 'l2_only'));
  const l2Nets = allNets.filter((n) => n.internet_access === 'l2_only');

  const BUS_START_X = 236;
  const COMBO_RIGHT_X = 224;
  const CIDR_CENTER_X = 376;
  const ICON_SIZE = 40;
  const SUB_SPACING = 50;

  // Map every role_id -> list of L3 row indices it appears on
  const roleRows: Record<string, { rowIndex: number; net: Layer3NetworkView; member: Layer3MemberNode }[]> =
    {};
  const gatewayRowByRole: Record<string, number> = {};

  l3Nets.forEach((net, rowIndex) => {
    if (net.gateway_role_id) {
      gatewayRowByRole[net.gateway_role_id] = rowIndex;
    }
    for (const m of net.members ?? []) {
      (roleRows[m.role_id] ??= []).push({ rowIndex, net, member: m });
    }
  });

  // Identify multi-homed non-gateway roles (like RECORDING-PC) vs gateway bridges (like av-ddwrt-ap)
  const multiHomedRoles: string[] = [];
  const gatewayBridgeRoles: string[] = [];
  for (const [rid, appearances] of Object.entries(roleRows)) {
    if (appearances.length < 2) continue;
    if (gatewayRowByRole[rid] !== undefined) {
      gatewayBridgeRoles.push(rid);
    } else {
      multiHomedRoles.push(rid);
    }
  }
  multiHomedRoles.sort();
  const multiHomedSet = new Set(multiHomedRoles);
  const gatewayBridgeSet = new Set(gatewayBridgeRoles);

  // Per-row classification of standalone APs & other hosts
  const rowAps: Layer3MemberNode[][] = l3Nets.map((net) => {
    const ssidBroadcasters = new Set<string>();
    for (const s of net.ssids ?? []) {
      for (const rid of s.broadcast_role_ids ?? []) ssidBroadcasters.add(rid);
    }
    return (net.members ?? []).filter(
      (m) =>
        m.role_id !== net.gateway_role_id &&
        !multiHomedSet.has(m.role_id) &&
        (m.role === 'access_point' || ssidBroadcasters.has(m.role_id)),
    );
  });

  // Compute X positions for standalone APs and multi-homed columns
  const AP_START_X = 568;
  const AP_STEP_X = 186;
  const maxApCount = Math.max(0, ...rowAps.map((a) => a.length));
  const maxApRightX = maxApCount > 0 ? AP_START_X + (maxApCount - 1) * AP_STEP_X + 66 : 550;

  const MULTI_START_X = Math.max(660, maxApRightX + 108);
  const MULTI_STEP_X = 190;
  const maxMultiRightX =
    multiHomedRoles.length > 0
      ? MULTI_START_X + (multiHomedRoles.length - 1) * MULTI_STEP_X + 140
      : MULTI_START_X;

  // Also account for "Show All Devices" host strip width
  const rowOtherMembers: Layer3MemberNode[][] = l3Nets.map((net, idx) => {
    const apIds = new Set(rowAps[idx].map((a) => a.role_id));
    return (net.members ?? []).filter(
      (m) =>
        m.role_id !== net.gateway_role_id &&
        !apIds.has(m.role_id) &&
        !multiHomedSet.has(m.role_id) &&
        !gatewayBridgeSet.has(m.role_id),
    );
  });

  const maxOtherCount = showAllDevices ? Math.max(0, ...rowOtherMembers.map((h) => h.length)) : 0;
  const maxOtherRightX =
    maxOtherCount > 0
      ? 472 + (maxOtherCount - 1) * 116 + (multiHomedRoles.length > 0 ? 110 : 0) + 90
      : 0;

  let busEndX = Math.max(920, maxApRightX + 90, maxMultiRightX + 36, maxOtherRightX + 36);

  // Vertical Y positioning for each L3 row
  const rows: SubnetRowLayout[] = [];
  let cursorY = 26;

  l3Nets.forEach((net, rowIndex) => {
    const gwRoleId = net.gateway_role_id;
    // Order SSIDs bottom-to-top: gateway-only closest to bus -> full-LAN -> guest-isolated highest
    const ssids = [...(net.ssids ?? [])].sort((a, b) => {
      const rank = (s: Layer3SsidView) => {
        if (s.guest_isolated || s.local_access === 'guest_isolated') return 3;
        const roles = s.broadcast_role_ids ?? [];
        const gwOnly = gwRoleId != null && roles.length > 0 && roles.every((r) => r === gwRoleId);
        if (gwOnly) return 0;
        if (s.internet_access === 'blocked') return 1;
        return 2;
      };
      const diff = rank(a) - rank(b);
      return diff !== 0 ? diff : a.ssid.localeCompare(b.ssid);
    });
    const aps = rowAps[rowIndex];
    const hasInternet = net.internet_access === 'nat' || net.internet_access === 'routed';
    const gwMember = net.gateway_role_id
      ? (net.members ?? []).find((m) => m.role_id === net.gateway_role_id) ?? null
      : null;

    // Height needed above busY
    const hasAps = aps.length > 0;
    const firstSsidOffset = hasAps ? 132 : 76;
    const ssidStepY = 40;
    const ssidTopNeed =
      ssids.length > 0 ? firstSsidOffset + (ssids.length - 1) * ssidStepY + 26 : 0;
    const internetTopNeed = hasInternet && gwMember ? 208 : 0;
    const comboTopNeed = gwMember ? 96 : 44;
    const apTopNeed = hasAps ? 102 : 0;

    // Extra corridor space if this row is bridged to the previous row by a multi-homed device
    const hasMultiFromPrev =
      rowIndex > 0 &&
      multiHomedRoles.some((rid) => {
        const rs = roleRows[rid].map((a) => a.rowIndex);
        return rs.includes(rowIndex - 1) && rs.includes(rowIndex);
      });
    const minInterBusNeed = hasMultiFromPrev ? 112 : 20;

    const topExtent = Math.max(
      comboTopNeed,
      internetTopNeed,
      ssidTopNeed,
      apTopNeed,
      minInterBusNeed,
    );
    const busY = cursorY + topExtent;

    // Build Gateway Combo Box
    let gateway: GatewayComboLayout | null = null;
    if (gwMember) {
      const gwSsidIndices: number[] = [];
      ssids.forEach((s, sIdx) => {
        if ((s.broadcast_role_ids ?? []).includes(gwMember.role_id)) {
          gwSsidIndices.push(sIdx);
        }
      });

      const hasFirewall = hasInternet;
      const hasDhcp = net.dhcp_role_id === gwMember.role_id || gwMember.is_dhcp;
      const hasAp = gwSsidIndices.length > 0;

      const topIcons: ('firewall' | 'dhcp' | 'ap')[] = [];
      if (hasFirewall) topIcons.push('firewall');
      if (hasDhcp) topIcons.push('dhcp');
      if (hasAp) topIcons.push('ap');

      const cols = Math.max(1, topIcons.length);
      const boxW = cols * SUB_SPACING + 22;
      const boxH = topIcons.length > 0 ? 108 : 60;
      const boxX = COMBO_RIGHT_X - boxW;
      const boxY = topIcons.length > 0 ? busY - 78 : busY - 30;
      const topRowY = busY - 50;

      const iconCenters: Record<string, { cx: number; cy: number }> = {};
      topIcons.forEach((kind, idx) => {
        iconCenters[kind] = {
          cx: boxX + 11 + SUB_SPACING / 2 + idx * SUB_SPACING,
          cy: topRowY,
        };
      });

      // Router sits on bottom row directly under the rightmost top-row icon
      const routerCx =
        topIcons.length > 0
          ? iconCenters[topIcons[topIcons.length - 1]].cx
          : boxX + boxW / 2;

      gateway = {
        member: gwMember,
        boxX,
        boxY,
        boxW,
        boxH,
        hasFirewall,
        hasDhcp,
        hasAp,
        firewallPos: iconCenters.firewall,
        dhcpPos: iconCenters.dhcp,
        apPos: iconCenters.ap,
        routerPos: { cx: routerCx, cy: busY },
        cloudPos: iconCenters.firewall
          ? { cx: iconCenters.firewall.cx, cy: busY - 174 }
          : undefined,
        ssidIndices: gwSsidIndices,
      };
    }

    // Build Standalone APs
    const standaloneAps: StandaloneApLayout[] = aps.map((ap, idx) => {
      const cx = AP_START_X + idx * AP_STEP_X;
      const cy = busY - 68;
      const ssidIndices: number[] = [];
      ssids.forEach((s, sIdx) => {
        if ((s.broadcast_role_ids ?? []).includes(ap.role_id)) {
          ssidIndices.push(sIdx);
        }
      });
      return { member: ap, cx, cy, ssidIndices };
    });

    // Build Dashed SSID Bars above this bus
    // Keep each bar trimmed neatly to its rightmost broadcasting AP so it never clutters
    // the open multi-homed workstation corridor on the right!
    const ssidStartX = 266;
    const ssidLayouts: SsidBarLayout[] = ssids.map((s, sIdx) => {
      const y = busY - firstSsidOffset - sIdx * ssidStepY;
      const meta = ssidAccessMeta(s);
      const labelText = `SSID: ${s.ssid}`;
      const tagText = meta.shortTag;
      const fullCharLen = labelText.length + (tagText ? tagText.length + 5 : 0);
      const labelHalfW = Math.max(66, fullCharLen * 3.75 + 16);

      // Find rightmost AP broadcasting this SSID
      let rightmostX = 560;
      standaloneAps.forEach((ap) => {
        if (ap.ssidIndices.includes(sIdx)) {
          const stemX = ap.cx + ICON_SIZE / 2 + 14 + ap.ssidIndices.indexOf(sIdx) * 12;
          rightmostX = Math.max(rightmostX, stemX + 46);
        }
      });
      const endX = Math.min(busEndX - 10, Math.max(rightmostX, ssidStartX + labelHalfW * 2 + 80));
      const labelX = Math.min(
        Math.max(ssidStartX + labelHalfW + 38, 410),
        endX - labelHalfW - 24,
      );

      return {
        ssid: s,
        y,
        startX: ssidStartX,
        endX,
        labelX,
        labelHalfW,
        labelText,
        tagText,
        kind: meta.kind,
      };
    });

    // Build Other Modeled Hosts (if showAllDevices is enabled)
    const others = rowOtherMembers[rowIndex];
    const otherHosts: OtherHostLayout[] = [];
    if (showAllDevices && others.length > 0) {
      let hx = 472;
      for (const m of others) {
        // Avoid placing directly under a multi-homed vertical stem
        while (
          multiHomedRoles.some((_, mIdx) => Math.abs(hx - (MULTI_START_X + mIdx * MULTI_STEP_X)) < 68)
        ) {
          hx += 84;
        }
        otherHosts.push({ member: m, cx: hx, cy: busY + 56 });
        if (hx + 84 > busEndX) busEndX = hx + 84;
        hx += 116;
      }
    }

    const cidrLabel = net.cidr ?? truncate(net.name, 22);
    const subLabel = net.cidr
      ? `${net.vlan_id != null ? `VLAN ${net.vlan_id} · ` : ''}${truncate(net.name, 24)}`
      : net.vlan_id != null
        ? `VLAN ${net.vlan_id}`
        : null;
    const cidrHalfW = Math.max(62, cidrLabel.length * 4.35 + 14);

    rows.push({
      net,
      rowIndex,
      busY,
      busStartX: BUS_START_X,
      busEndX,
      cidrCenterX: CIDR_CENTER_X,
      cidrHalfW,
      cidrLabel,
      subLabel,
      gateway,
      ssids: ssidLayouts,
      standaloneAps,
      otherHosts,
      hiddenHostCount: showAllDevices ? 0 : others.length,
    });

    // Advance cursorY below this row
    const gwBottom = gwMember ? 74 : 26;
    const hostsBottom = showAllDevices && otherHosts.length > 0 ? 114 : 0;
    cursorY = busY + Math.max(gwBottom, hostsBottom) + 18;
  });

  // Place Multi-Homed Devices cleanly in the corridor between their spanned subnet buses
  const multiHomedNodes: MultiHomedNodeLayout[] = multiHomedRoles.map((rid, mIdx) => {
    const apps = [...roleRows[rid]].sort((a, b) => a.rowIndex - b.rowIndex);
    const first = apps[0];
    const second = apps[1];
    const yTop = rows[first.rowIndex].busY;
    const yBot = rows[second.rowIndex].busY;
    const cx = MULTI_START_X + mIdx * MULTI_STEP_X;
    const cy = (yTop + yBot) / 2;

    return {
      roleId: rid,
      displayName: first.member.display_name,
      role: first.member.role,
      status: first.member.status,
      cx,
      cy,
      attachments: apps.map((a) => ({
        rowIndex: a.rowIndex,
        netId: a.net.network_id,
        busY: rows[a.rowIndex].busY,
        ip: a.member.ip_address ?? null,
        interfaceLabel: a.member.interface_label ?? null,
      })),
    };
  });

  // Place Gateway Management Bridges (e.g. air-gapped router whose WAN taps another subnet)
  const gatewayBridges: GatewayBridgeLayout[] = [];
  let bridgeLaneIdx = 0;
  for (const rid of gatewayBridgeRoles) {
    const gwRowIdx = gatewayRowByRole[rid];
    const gwRow = rows[gwRowIdx];
    if (!gwRow?.gateway) continue;
    for (const app of roleRows[rid]) {
      if (app.rowIndex === gwRowIdx) continue;
      const targetRow = rows[app.rowIndex];
      const laneX = BUS_START_X + 12 + bridgeLaneIdx * 14;
      bridgeLaneIdx += 1;
      const goingUp = targetRow.busY < gwRow.busY;
      gatewayBridges.push({
        roleId: rid,
        displayName: app.member.display_name,
        gatewayRowIndex: gwRowIdx,
        targetRowIndex: app.rowIndex,
        fromX: gwRow.gateway.boxX + gwRow.gateway.boxW - 22,
        fromY: goingUp ? gwRow.gateway.boxY : gwRow.gateway.boxY + gwRow.gateway.boxH,
        laneX,
        toY: targetRow.busY,
        ipLabel: app.member.ip_address
          ? `${app.member.ip_address}${app.member.interface_label ? ` (${app.member.interface_label})` : ''}`
          : app.member.interface_label ?? 'Mgmt Bridge',
        isAirGapped:
          gwRow.net.internet_access === 'air_gapped' ||
          targetRow.net.internet_access === 'air_gapped',
      });
    }
  }

  // Place L2-Only Isolated Fabrics neatly at the bottom
  const l2Fabrics: L2FabricLayout[] = [];
  if (l2Nets.length > 0) {
    cursorY += 16;
    for (const net of l2Nets) {
      const busY = cursorY + 42;
      const label = `${truncate(net.name, 26)} (L2 Only)`;
      const labelHalfW = Math.max(82, label.length * 3.8 + 16);
      const members = (net.members ?? []).map((m, idx) => ({
        member: m,
        cx: 568 + idx * 145,
        cy: busY + 56,
      }));
      l2Fabrics.push({
        net,
        busY,
        busStartX: BUS_START_X,
        busEndX,
        labelCenterX: CIDR_CENTER_X,
        labelHalfW,
        members,
      });
      cursorY = busY + (members.length > 0 ? 116 : 42);
    }
  }

  // Align all rows to the final computed busEndX
  for (const r of rows) r.busEndX = busEndX;
  for (const f of l2Fabrics) f.busEndX = busEndX;
  const totalW = busEndX + 44;

  const totalH = Math.max(360, cursorY + 24);
  return {
    totalW,
    totalH,
    rows,
    multiHomedNodes,
    gatewayBridges,
    l2Fabrics,
  };
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function Layer3Diagram({
  data,
  selectedRoleId,
  onSelectRole,
}: {
  data: Layer3TopologyResponse;
  selectedRoleId: string | null;
  onSelectRole: (roleId: string) => void;
}) {
  const [selectedNetId, setSelectedNetId] = useState<string | null>(null);
  const [showAllDevices, setShowAllDevices] = useState(false);
  const [showClients, setShowClients] = useState(true);
  const [schematicTheme, setSchematicTheme] = useState<SchematicTheme>('light');

  const palette = getSchematicPalette(schematicTheme);
  const layout = useMemo(
    () => buildBusSchematicLayout(data, showAllDevices),
    [data, showAllDevices],
  );

  if (!data.networks?.length) {
    return (
      <EmptyState
        title="No Layer 3 networks detected yet"
        description="Declare networks in topology.yaml or let active plugins report device/client IPs."
      />
    );
  }

  const allSsids = data.ssids ?? [];
  const netById = Object.fromEntries(data.networks.map((n) => [n.network_id, n]));
  const visibleNetworks = selectedNetId
    ? data.networks.filter((n) => n.network_id === selectedNetId)
    : data.networks;

  return (
    <div className="space-y-5">
      {/* Bus-Line Layer 3 & Wireless Schematic */}
      <Card
        title="Layer 3 & Wireless Bus-Line Schematic"
        subtitle="Thick solid lines represent wired subnets; thick dashed lines represent wireless SSIDs. Click any device to inspect or any subnet bar to filter."
        action={
          <div className="flex flex-wrap items-center gap-2">
            {selectedNetId && (
              <button
                type="button"
                onClick={() => setSelectedNetId(null)}
                className="rounded-lg border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-xs font-medium text-sky-300 cursor-pointer"
              >
                Show All Subnets
              </button>
            )}
            <button
              type="button"
              onClick={() => setShowAllDevices((v) => !v)}
              className={`rounded-lg border px-2.5 py-1 text-xs font-medium cursor-pointer ${
                showAllDevices
                  ? 'border-sky-500/40 bg-sky-500/15 text-sky-300'
                  : 'border-slate-700 bg-slate-900 text-slate-400 hover:text-slate-200'
              }`}
            >
              {showAllDevices ? 'All Modeled Devices' : 'Key Elements Only'}
            </button>
            <button
              type="button"
              onClick={() => setSchematicTheme((t) => (t === 'light' ? 'dark' : 'light'))}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-300 hover:border-slate-500 cursor-pointer"
              title="Toggle schematic canvas style"
            >
              {schematicTheme === 'light' ? (
                <>
                  <Moon className="h-3.5 w-3.5" /> Dark Canvas
                </>
              ) : (
                <>
                  <Sun className="h-3.5 w-3.5" /> Paper Canvas
                </>
              )}
            </button>
            <button
              type="button"
              onClick={() => setShowClients((v) => !v)}
              className={`rounded-lg border px-2.5 py-1 text-xs font-medium cursor-pointer ${
                showClients
                  ? 'border-sky-500/40 bg-sky-500/15 text-sky-300'
                  : 'border-slate-700 bg-slate-900 text-slate-400'
              }`}
            >
              Clients: {showClients ? 'Shown' : 'Hidden'}
            </button>
          </div>
        }
      >
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-slate-400 mb-3">
          <span className="font-semibold text-slate-200">━━ Wired Subnet (L3)</span>
          <span className="font-semibold text-slate-300">━ ━ Wireless SSID</span>
          <span className="font-semibold text-rose-400">━ ━ Guest SSID (No Local LAN)</span>
          <span className="font-semibold text-amber-300">━ ━ Air-Gapped SSID / Mgmt Bridge</span>
          {(data.multi_homed_roles?.length ?? 0) > 0 && (
            <span className="inline-flex items-center gap-1 text-amber-200">
              <ShieldAlert className="h-3.5 w-3.5" />
              Multi-homed:{' '}
              <code className="text-amber-300">{data.multi_homed_roles!.join(', ')}</code>
            </span>
          )}
        </div>

        <div
          className="overflow-x-auto rounded-xl border p-4 transition-colors"
          style={{
            backgroundColor: palette.canvasBg,
            borderColor: palette.canvasBorder,
          }}
        >
          <svg
            viewBox={`0 0 ${layout.totalW} ${layout.totalH}`}
            className="w-full min-w-[820px] h-auto block select-none"
          >
            {/* 1. Render Each L3 Subnet Row: Thick Solid Bus, Dashed SSID Bars, Gateway Combo, Standalone APs, Hosts */}
            {layout.rows.map((row) => {
              const isNetSelected = selectedNetId === row.net.network_id;
              const dimmed = selectedNetId !== null && !isNetSelected;
              const busStroke = isNetSelected ? palette.iconAccent : palette.busSolid;

              return (
                <g key={row.net.network_id} opacity={dimmed ? 0.25 : 1} className="transition-opacity">
                  {/* Thick Dashed SSID Bars Floating Above This Subnet */}
                  {row.ssids.map((sBar) => {
                    const barColor =
                      sBar.kind === 'guest'
                        ? palette.busDashedGuest
                        : sBar.kind === 'airgap'
                          ? palette.busDashedAirgap
                          : palette.busDashed;
                    const gapLeft = sBar.labelX - sBar.labelHalfW;
                    const gapRight = sBar.labelX + sBar.labelHalfW;

                    return (
                      <g key={`${row.net.network_id}-ssid-${sBar.ssid.ssid}-${sBar.ssid.provider_plugin}`}>
                        {/* Left dashed segment */}
                        {gapLeft > sBar.startX + 6 && (
                          <line
                            x1={sBar.startX}
                            y1={sBar.y}
                            x2={gapLeft}
                            y2={sBar.y}
                            stroke={barColor}
                            strokeWidth={4.2}
                            strokeDasharray="12 9"
                          />
                        )}
                        {/* Right dashed segment */}
                        {sBar.endX > gapRight + 6 && (
                          <line
                            x1={gapRight}
                            y1={sBar.y}
                            x2={sBar.endX}
                            y2={sBar.y}
                            stroke={barColor}
                            strokeWidth={4.2}
                            strokeDasharray="12 9"
                          />
                        )}
                        {/* Inline SSID Label */}
                        <text
                          x={sBar.labelX}
                          y={sBar.y + 4}
                          textAnchor="middle"
                          fill={sBar.kind === 'lan' ? palette.labelPrimary : barColor}
                          fontSize={12}
                          fontWeight={700}
                        >
                          {sBar.labelText}
                          {sBar.tagText ? ` (${sBar.tagText})` : ''}
                        </text>
                      </g>
                    );
                  })}

                  {/* Thick Solid Subnet Bus Bar (split cleanly around inline CIDR label) */}
                  <g
                    onClick={() =>
                      setSelectedNetId((cur) =>
                        cur === row.net.network_id ? null : row.net.network_id,
                      )
                    }
                    className="cursor-pointer"
                  >
                    {/* Invisible wider click hit-area */}
                    <rect
                      x={row.busStartX}
                      y={row.busY - 12}
                      width={row.busEndX - row.busStartX}
                      height={24}
                      fill="transparent"
                    />
                    {/* Left thick solid stub */}
                    <line
                      x1={row.busStartX}
                      y1={row.busY}
                      x2={row.cidrCenterX - row.cidrHalfW}
                      y2={row.busY}
                      stroke={busStroke}
                      strokeWidth={4.4}
                      strokeLinecap="butt"
                    />
                    {/* Right thick solid bus */}
                    <line
                      x1={row.cidrCenterX + row.cidrHalfW}
                      y1={row.busY}
                      x2={row.busEndX}
                      y2={row.busY}
                      stroke={busStroke}
                      strokeWidth={4.4}
                      strokeLinecap="butt"
                    />
                    {/* Inline CIDR / Subnet Label */}
                    <text
                      x={row.cidrCenterX}
                      y={row.busY + 4.5}
                      textAnchor="middle"
                      fill={isNetSelected ? palette.iconAccent : palette.labelPrimary}
                      fontSize={13}
                      fontWeight={700}
                    >
                      {row.cidrLabel}
                    </text>
                    {row.subLabel && (
                      <text
                        x={row.cidrCenterX}
                        y={row.busY + 20}
                        textAnchor="middle"
                        fill={palette.labelMuted}
                        fontSize={10}
                      >
                        {row.subLabel}
                      </text>
                    )}
                    {/* Gateway IP right below left bus stub */}
                    {row.net.gateway_ip && (
                      <text
                        x={(row.busStartX + (row.cidrCenterX - row.cidrHalfW)) / 2}
                        y={row.busY + 18}
                        textAnchor="middle"
                        fill={palette.labelSecondary}
                        fontSize={10.5}
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {row.net.gateway_ip}
                      </text>
                    )}
                  </g>

                  {/* Compact Summary Pill at Right End of Bus when non-key hosts are collapsed */}
                  {(row.hiddenHostCount > 0 || (row.net.client_count ?? 0) > 0) && (
                    <g
                      onClick={() => {
                        if (row.hiddenHostCount > 0) setShowAllDevices(true);
                      }}
                      className={row.hiddenHostCount > 0 ? 'cursor-pointer' : undefined}
                    >
                      <rect
                        x={row.busEndX - 154}
                        y={row.busY - 26}
                        width={154}
                        height={19}
                        rx={9.5}
                        fill={palette.pillBg}
                        stroke={palette.pillBorder}
                        strokeWidth={1}
                      />
                      <text
                        x={row.busEndX - 77}
                        y={row.busY - 13}
                        textAnchor="middle"
                        fill={palette.labelMuted}
                        fontSize={9.5}
                        fontWeight={600}
                      >
                        {row.hiddenHostCount > 0
                          ? `+${row.hiddenHostCount} devices · ${row.net.client_count ?? 0} clients`
                          : `${row.net.client_count ?? 0} active clients`}
                      </text>
                    </g>
                  )}

                  {/* Gateway Multi-Function Combo Box (Left Anchor) */}
                  {row.gateway && (() => {
                    const gw = row.gateway;
                    const isGwSelected = selectedRoleId === gw.member.role_id;
                    const [nameL1, nameL2] = splitTwoLines(gw.member.display_name, 19);

                    return (
                      <g>
                        {/* Cloud Uplink above Firewall */}
                        {gw.cloudPos && gw.firewallPos && (
                          <g>
                            <line
                              x1={gw.firewallPos.cx}
                              y1={gw.firewallPos.cy - 19}
                              x2={gw.cloudPos.cx}
                              y2={gw.cloudPos.cy + 21}
                              stroke={palette.wire}
                              strokeWidth={1.5}
                            />
                            {/* Masked label on WAN wire */}
                            <rect
                              x={gw.cloudPos.cx - 38}
                              y={(gw.firewallPos.cy - 19 + gw.cloudPos.cy + 21) / 2 - 8}
                              width={76}
                              height={16}
                              rx={4}
                              fill={palette.canvasBg}
                            />
                            <text
                              x={gw.cloudPos.cx}
                              y={(gw.firewallPos.cy - 19 + gw.cloudPos.cy + 21) / 2 + 3.5}
                              textAnchor="middle"
                              fill={palette.labelSecondary}
                              fontSize={10}
                              fontWeight={600}
                            >
                              WAN / NAT
                            </text>
                            <AffinityIcon
                              kind="cloud"
                              cx={gw.cloudPos.cx}
                              cy={gw.cloudPos.cy}
                              size={42}
                              theme={schematicTheme}
                            />
                          </g>
                        )}

                        {/* Gateway AP -> SSID Dashed Bar Orthogonal Stems */}
                        {gw.apPos &&
                          gw.ssidIndices.map((sIdx, order) => {
                            const sBar = row.ssids[sIdx];
                            if (!sBar) return null;
                            const startX = gw.apPos!.cx + 19;
                            const startY = gw.apPos!.cy;
                            const cornerX = Math.max(sBar.startX + 12, gw.boxX + gw.boxW + 18) + order * 12;
                            const r = 8;
                            const d = `M ${startX} ${startY} L ${cornerX - r} ${startY} Q ${cornerX} ${startY} ${cornerX} ${startY - r} L ${cornerX} ${sBar.y}`;
                            return (
                              <path
                                key={`${row.net.network_id}-gw-ap-${sIdx}`}
                                d={d}
                                fill="none"
                                stroke={palette.wire}
                                strokeWidth={1.4}
                              />
                            );
                          })}

                        {/* Clickable Gateway Combo Box */}
                        <g
                          onClick={() => onSelectRole(gw.member.role_id)}
                          className="cursor-pointer"
                        >
                          {/* Connector from Router icon right edge into thick solid bus */}
                          <line
                            x1={gw.routerPos.cx + 19}
                            y1={row.busY}
                            x2={row.busStartX}
                            y2={row.busY}
                            stroke={busStroke}
                            strokeWidth={4.4}
                          />

                          {/* Rounded Enclosure */}
                          <rect
                            x={gw.boxX}
                            y={gw.boxY}
                            width={gw.boxW}
                            height={gw.boxH}
                            rx={16}
                            fill={palette.comboFill}
                            stroke={isGwSelected ? palette.iconAccent : palette.comboStroke}
                            strokeWidth={isGwSelected ? 2.4 : 1.3}
                          />

                          {/* Internal Orthogonal Wiring Connecting Sub-Functions to Router */}
                          {gw.firewallPos && (
                            <path
                              d={`M ${gw.firewallPos.cx} ${gw.firewallPos.cy + 19} L ${gw.firewallPos.cx} ${gw.routerPos.cy - 8} Q ${gw.firewallPos.cx} ${gw.routerPos.cy} ${gw.firewallPos.cx + 8} ${gw.routerPos.cy} L ${gw.routerPos.cx - 19} ${gw.routerPos.cy}`}
                              fill="none"
                              stroke={palette.wire}
                              strokeWidth={1.35}
                            />
                          )}
                          {gw.dhcpPos && (
                            <path
                              d={
                                Math.abs(gw.dhcpPos.cx - gw.routerPos.cx) < 4
                                  ? `M ${gw.dhcpPos.cx} ${gw.dhcpPos.cy + 19} L ${gw.routerPos.cx} ${gw.routerPos.cy - 19}`
                                  : `M ${gw.dhcpPos.cx} ${gw.dhcpPos.cy + 19} L ${gw.dhcpPos.cx} ${gw.routerPos.cy - 8} Q ${gw.dhcpPos.cx} ${gw.routerPos.cy} ${gw.dhcpPos.cx + 8} ${gw.routerPos.cy} L ${gw.routerPos.cx - 19} ${gw.routerPos.cy}`
                              }
                              fill="none"
                              stroke={palette.wire}
                              strokeWidth={1.35}
                            />
                          )}
                          {gw.apPos && (
                            <line
                              x1={gw.apPos.cx}
                              y1={gw.apPos.cy + 19}
                              x2={gw.routerPos.cx}
                              y2={gw.routerPos.cy - 19}
                              stroke={palette.wire}
                              strokeWidth={1.35}
                            />
                          )}

                          {/* Sub-Function Circular Affinity Icons */}
                          {gw.firewallPos && (
                            <AffinityIcon
                              kind="firewall"
                              cx={gw.firewallPos.cx}
                              cy={gw.firewallPos.cy}
                              size={38}
                              theme={schematicTheme}
                            />
                          )}
                          {gw.dhcpPos && (
                            <AffinityIcon
                              kind="dhcp"
                              cx={gw.dhcpPos.cx}
                              cy={gw.dhcpPos.cy}
                              size={38}
                              theme={schematicTheme}
                            />
                          )}
                          {gw.apPos && (
                            <AffinityIcon
                              kind="ap"
                              cx={gw.apPos.cx}
                              cy={gw.apPos.cy}
                              size={38}
                              theme={schematicTheme}
                            />
                          )}
                          <AffinityIcon
                            kind="router"
                            cx={gw.routerPos.cx}
                            cy={gw.routerPos.cy}
                            size={38}
                            theme={schematicTheme}
                            status={gw.member.status}
                            selected={isGwSelected}
                          />

                          {/* Gateway Display Name Centered Below Box */}
                          <text
                            x={gw.boxX + gw.boxW / 2}
                            y={gw.boxY + gw.boxH + 17}
                            textAnchor="middle"
                            fill={palette.labelPrimary}
                            fontSize={12}
                            fontWeight={600}
                          >
                            {nameL1}
                          </text>
                          {nameL2 && (
                            <text
                              x={gw.boxX + gw.boxW / 2}
                              y={gw.boxY + gw.boxH + 32}
                              textAnchor="middle"
                              fill={palette.labelPrimary}
                              fontSize={12}
                              fontWeight={600}
                            >
                              {nameL2}
                            </text>
                          )}
                        </g>
                      </g>
                    );
                  })()}

                  {/* Standalone Access Points Above This Subnet Bus */}
                  {row.standaloneAps.map((ap) => {
                    const isSel = selectedRoleId === ap.member.role_id;
                    const [apL1, apL2] = splitTwoLines(ap.member.display_name, 16);
                    return (
                      <g key={`${row.net.network_id}-ap-${ap.member.role_id}`}>
                        {/* Vertical stem DOWN to solid subnet bus */}
                        <line
                          x1={ap.cx}
                          y1={ap.cy + 20}
                          x2={ap.cx}
                          y2={row.busY}
                          stroke={palette.wire}
                          strokeWidth={1.4}
                        />
                        {/* IP Label masked cleanly on vertical stem */}
                        {ap.member.ip_address && (
                          <g>
                            <rect
                              x={ap.cx - 44}
                              y={row.busY - 34}
                              width={88}
                              height={16}
                              rx={4}
                              fill={palette.canvasBg}
                            />
                            <text
                              x={ap.cx}
                              y={row.busY - 22.5}
                              textAnchor="middle"
                              fill={palette.labelSecondary}
                              fontSize={10.5}
                              fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                            >
                              {ap.member.ip_address}
                            </text>
                          </g>
                        )}

                        {/* Rounded orthogonal L-stems UP from AP right edge into each SSID dashed bar */}
                        {ap.ssidIndices.map((sIdx, order) => {
                          const sBar = row.ssids[sIdx];
                          if (!sBar) return null;
                          const sx = ap.cx + 20;
                          const sy = ap.cy;
                          const cornerX = sx + 16 + order * 13;
                          const r = 8;
                          const d = `M ${sx} ${sy} L ${cornerX - r} ${sy} Q ${cornerX} ${sy} ${cornerX} ${sy - r} L ${cornerX} ${sBar.y}`;
                          return (
                            <path
                              key={`${ap.member.role_id}-ssid-${sIdx}`}
                              d={d}
                              fill="none"
                              stroke={palette.wire}
                              strokeWidth={1.4}
                            />
                          );
                        })}

                        {/* Clickable AP Circle + Left-Aligned Name */}
                        <g
                          onClick={() => onSelectRole(ap.member.role_id)}
                          className="cursor-pointer"
                        >
                          <AffinityIcon
                            kind="ap"
                            cx={ap.cx}
                            cy={ap.cy}
                            size={40}
                            theme={schematicTheme}
                            status={ap.member.status}
                            selected={isSel}
                          />
                          <text
                            x={ap.cx - 26}
                            y={apL2 ? ap.cy - 2 : ap.cy + 4}
                            textAnchor="end"
                            fill={palette.labelPrimary}
                            fontSize={12}
                            fontWeight={600}
                          >
                            {apL1}
                          </text>
                          {apL2 && (
                            <text
                              x={ap.cx - 26}
                              y={ap.cy + 13}
                              textAnchor="end"
                              fill={palette.labelPrimary}
                              fontSize={12}
                              fontWeight={600}
                            >
                              {apL2}
                            </text>
                          )}
                        </g>
                      </g>
                    );
                  })}

                  {/* Optional Non-Key Modeled Devices Below the Bus (when All Devices toggled ON) */}
                  {row.otherHosts.map((h) => {
                    const isSel = selectedRoleId === h.member.role_id;
                    return (
                      <g
                        key={`${row.net.network_id}-host-${h.member.role_id}`}
                        onClick={() => onSelectRole(h.member.role_id)}
                        className="cursor-pointer"
                      >
                        <line
                          x1={h.cx}
                          y1={row.busY}
                          x2={h.cx}
                          y2={h.cy - 18}
                          stroke={palette.wire}
                          strokeWidth={1.35}
                        />
                        <AffinityIcon
                          kind={iconKindForRole(h.member.role)}
                          cx={h.cx}
                          cy={h.cy}
                          size={36}
                          theme={schematicTheme}
                          status={h.member.status}
                          selected={isSel}
                        />
                        <text
                          x={h.cx}
                          y={h.cy + 31}
                          textAnchor="middle"
                          fill={palette.labelPrimary}
                          fontSize={10.5}
                          fontWeight={600}
                        >
                          {truncate(h.member.display_name, 16)}
                        </text>
                        {h.member.ip_address && (
                          <text
                            x={h.cx}
                            y={h.cy + 44}
                            textAnchor="middle"
                            fill={palette.labelMuted}
                            fontSize={9.5}
                            fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                          >
                            {h.member.ip_address}
                          </text>
                        )}
                      </g>
                    );
                  })}
                </g>
              );
            })}

            {/* 2. Gateway Management Bridges (e.g., Air-Gapped AV Router WAN tapping IT Subnet) */}
            {layout.gatewayBridges.map((br) => {
              const stroke = br.isAirGapped ? palette.wireAirgap : palette.wire;
              const goingUp = br.toY < br.fromY;
              const stepY = goingUp ? br.fromY - 14 : br.fromY + 14;
              const r = 6;
              const pathD = goingUp
                ? `M ${br.fromX} ${br.fromY} L ${br.fromX} ${stepY + r} Q ${br.fromX} ${stepY} ${br.fromX + r} ${stepY} L ${br.laneX - r} ${stepY} Q ${br.laneX} ${stepY} ${br.laneX} ${stepY - r} L ${br.laneX} ${br.toY}`
                : `M ${br.fromX} ${br.fromY} L ${br.fromX} ${stepY - r} Q ${br.fromX} ${stepY} ${br.fromX + r} ${stepY} L ${br.laneX - r} ${stepY} Q ${br.laneX} ${stepY} ${br.laneX} ${stepY + r} L ${br.laneX} ${br.toY}`;
              const midY = (br.toY + stepY) / 2;
              const pillText = br.isAirGapped
                ? `${br.ipLabel} · Air-Gapped`
                : br.ipLabel;
              const pillW = Math.max(108, pillText.length * 5.6 + 16);

              return (
                <g
                  key={`gw-bridge-${br.roleId}-${br.targetRowIndex}`}
                  onClick={() => onSelectRole(br.roleId)}
                  className="cursor-pointer"
                >
                  <path
                    d={pathD}
                    fill="none"
                    stroke={stroke}
                    strokeWidth={1.6}
                    strokeDasharray={br.isAirGapped ? '5 4' : undefined}
                  />
                  <circle cx={br.laneX} cy={br.toY} r={3.5} fill={stroke} />
                  <rect
                    x={br.laneX + 6}
                    y={midY - 9}
                    width={pillW}
                    height={18}
                    rx={4}
                    fill={palette.pillBg}
                    stroke={stroke}
                    strokeWidth={1}
                  />
                  <text
                    x={br.laneX + 6 + pillW / 2}
                    y={midY + 3.2}
                    textAnchor="middle"
                    fill={br.isAirGapped ? stroke : palette.labelSecondary}
                    fontSize={9.5}
                    fontWeight={600}
                  >
                    {pillText}
                  </text>
                </g>
              );
            })}

            {/* 3. Dual-Homed / Multi-Homed Devices Centered Between Their Spanned Subnet Buses */}
            {layout.multiHomedNodes.map((node) => {
              const isSel = selectedRoleId === node.roleId;
              const primary = node.attachments[0];
              const secondary = node.attachments[1];
              const extras = node.attachments.slice(2);
              const [nL1, nL2] = splitTwoLines(node.displayName, 17);

              return (
                <g key={`multi-${node.roleId}`}>
                  {/* Upper Stem to Primary Bus */}
                  <line
                    x1={node.cx}
                    y1={primary.busY}
                    x2={node.cx}
                    y2={node.cy - 21}
                    stroke={palette.wire}
                    strokeWidth={1.5}
                  />
                  <circle cx={node.cx} cy={primary.busY} r={3} fill={palette.wire} />
                  {(primary.ip || primary.interfaceLabel) && (
                    <g>
                      <rect
                        x={node.cx - 48}
                        y={(primary.busY + (node.cy - 21)) / 2 - 8}
                        width={96}
                        height={16}
                        rx={4}
                        fill={palette.canvasBg}
                      />
                      <text
                        x={node.cx}
                        y={(primary.busY + (node.cy - 21)) / 2 + 3.5}
                        textAnchor="middle"
                        fill={palette.labelSecondary}
                        fontSize={10.5}
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {primary.ip ?? primary.interfaceLabel}
                      </text>
                    </g>
                  )}

                  {/* Lower Stem to Secondary Bus */}
                  <line
                    x1={node.cx}
                    y1={node.cy + 21}
                    x2={node.cx}
                    y2={secondary.busY}
                    stroke={palette.wire}
                    strokeWidth={1.5}
                  />
                  <circle cx={node.cx} cy={secondary.busY} r={3} fill={palette.wire} />
                  {(secondary.ip || secondary.interfaceLabel) && (
                    <g>
                      <rect
                        x={node.cx - 48}
                        y={(secondary.busY + (node.cy + 21)) / 2 - 8}
                        width={96}
                        height={16}
                        rx={4}
                        fill={palette.canvasBg}
                      />
                      <text
                        x={node.cx}
                        y={(secondary.busY + (node.cy + 21)) / 2 + 3.5}
                        textAnchor="middle"
                        fill={palette.labelSecondary}
                        fontSize={10.5}
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {secondary.ip ?? secondary.interfaceLabel}
                      </text>
                    </g>
                  )}

                  {/* 3rd+ Spanned Subnet Drops (with schematic bridge-hop over intervening bus!) */}
                  {extras.map((att, eIdx) => {
                    const laneX = node.cx + 34 + eIdx * 18;
                    const startY = node.cy + 14;
                    const hopY = secondary.busY;
                    const r = 7;
                    // Drop from icon right-bottom -> jog to laneX -> bridge-hop over secondary bus -> land on att.busY
                    const d = [
                      `M ${node.cx + 15} ${startY}`,
                      `L ${laneX - 6} ${startY}`,
                      `Q ${laneX} ${startY} ${laneX} ${startY + 6}`,
                      `L ${laneX} ${hopY - r}`,
                      `A ${r} ${r} 0 0 1 ${laneX} ${hopY + r}`,
                      `L ${laneX} ${att.busY}`,
                    ].join(' ');
                    const lbl = att.ip ?? att.interfaceLabel ?? 'Direct NIC';
                    const lblY = (hopY + att.busY) / 2;

                    return (
                      <g key={`multi-${node.roleId}-extra-${att.netId}`}>
                        <path
                          d={d}
                          fill="none"
                          stroke={palette.wire}
                          strokeWidth={1.4}
                          strokeDasharray="4 3"
                        />
                        <circle cx={laneX} cy={att.busY} r={3} fill={palette.wire} />
                        <rect
                          x={laneX - 42}
                          y={lblY - 8}
                          width={84}
                          height={16}
                          rx={4}
                          fill={palette.canvasBg}
                        />
                        <text
                          x={laneX}
                          y={lblY + 3.5}
                          textAnchor="middle"
                          fill={palette.labelSecondary}
                          fontSize={10}
                          fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                        >
                          {truncate(lbl, 14)}
                        </text>
                      </g>
                    );
                  })}

                  {/* Clickable Multi-Homed Device Circle + Right-Aligned Name */}
                  <g
                    onClick={() => onSelectRole(node.roleId)}
                    className="cursor-pointer"
                  >
                    <AffinityIcon
                      kind={iconKindForRole(node.role)}
                      cx={node.cx}
                      cy={node.cy}
                      size={42}
                      theme={schematicTheme}
                      status={node.status}
                      selected={isSel}
                    />
                    <text
                      x={node.cx + 28}
                      y={nL2 ? node.cy - 2 : node.cy + 4}
                      textAnchor="start"
                      fill={palette.labelPrimary}
                      fontSize={12.5}
                      fontWeight={600}
                    >
                      {nL1}
                    </text>
                    {nL2 && (
                      <text
                        x={node.cx + 28}
                        y={node.cy + 13}
                        textAnchor="start"
                        fill={palette.labelPrimary}
                        fontSize={12.5}
                        fontWeight={600}
                      >
                        {nL2}
                      </text>
                    )}
                  </g>
                </g>
              );
            })}

            {/* 4. Isolated Layer 2 Only Fabrics (e.g., Dedicated Audio / Milan AVB) */}
            {layout.l2Fabrics.map((fab) => {
              const isNetSelected = selectedNetId === fab.net.network_id;
              const dimmed = selectedNetId !== null && !isNetSelected;
              const labelText = `${truncate(fab.net.name, 26)} (L2 Only)`;

              return (
                <g key={fab.net.network_id} opacity={dimmed ? 0.25 : 1}>
                  <line
                    x1={32}
                    y1={fab.busY - 34}
                    x2={layout.totalW - 32}
                    y2={fab.busY - 34}
                    stroke={palette.canvasBorder}
                    strokeWidth={1}
                    strokeDasharray="4 4"
                  />
                  <g
                    onClick={() =>
                      setSelectedNetId((cur) =>
                        cur === fab.net.network_id ? null : fab.net.network_id,
                      )
                    }
                    className="cursor-pointer"
                  >
                    <line
                      x1={fab.busStartX}
                      y1={fab.busY}
                      x2={fab.labelCenterX - fab.labelHalfW}
                      y2={fab.busY}
                      stroke={palette.busL2}
                      strokeWidth={4}
                      strokeDasharray="7 6"
                    />
                    <line
                      x1={fab.labelCenterX + fab.labelHalfW}
                      y1={fab.busY}
                      x2={fab.busEndX}
                      y2={fab.busY}
                      stroke={palette.busL2}
                      strokeWidth={4}
                      strokeDasharray="7 6"
                    />
                    <text
                      x={fab.labelCenterX}
                      y={fab.busY + 4}
                      textAnchor="middle"
                      fill={palette.busL2}
                      fontSize={12}
                      fontWeight={700}
                    >
                      {labelText}
                    </text>
                  </g>

                  {fab.members.map(({ member, cx, cy }) => {
                    const isSel = selectedRoleId === member.role_id;
                    return (
                      <g
                        key={`${fab.net.network_id}-m-${member.role_id}`}
                        onClick={() => onSelectRole(member.role_id)}
                        className="cursor-pointer"
                      >
                        <line
                          x1={cx}
                          y1={fab.busY}
                          x2={cx}
                          y2={cy - 19}
                          stroke={palette.wire}
                          strokeWidth={1.4}
                        />
                        <AffinityIcon
                          kind={iconKindForRole(member.role)}
                          cx={cx}
                          cy={cy}
                          size={38}
                          theme={schematicTheme}
                          status={member.status}
                          selected={isSel}
                          colorOverride={palette.busL2}
                        />
                        <text
                          x={cx}
                          y={cy + 32}
                          textAnchor="middle"
                          fill={palette.labelPrimary}
                          fontSize={11}
                          fontWeight={600}
                        >
                          {truncate(member.display_name, 18)}
                        </text>
                      </g>
                    );
                  })}
                </g>
              );
            })}
          </svg>
        </div>
      </Card>

      {/* Dedicated Cross-Provider Wireless SSIDs & Access Policies Matrix */}
      {allSsids.length > 0 && (
        <Card
          title={`Wireless SSIDs & Access Policies (${allSsids.length})`}
          subtitle="Shows every SSID across Omada, DD-WRT, OpenWrt, and unmanaged consumer APs — including Guest Networks that block local LAN access."
        >
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="pb-2.5 pr-4 font-semibold">SSID / Bands</th>
                  <th className="pb-2.5 pr-4 font-semibold">Local LAN Access</th>
                  <th className="pb-2.5 pr-4 font-semibold">Internet Access</th>
                  <th className="pb-2.5 pr-4 font-semibold">Backing Subnet / VLAN</th>
                  <th className="pb-2.5 pr-4 font-semibold">Broadcasting APs</th>
                  <th className="pb-2.5 font-semibold">Provider / Clients</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {allSsids.map((s) => {
                  const meta = ssidAccessMeta(s);
                  const net = s.network_id ? netById[s.network_id] : undefined;
                  return (
                    <tr key={`${s.ssid}-${s.provider_plugin}`} className="hover:bg-slate-800/35">
                      <td className="py-3 pr-4">
                        <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                          <Wifi className="h-3.5 w-3.5 text-sky-400 shrink-0" />
                          <span>{s.ssid}</span>
                          {s.hidden && <Badge tone="neutral">Hidden</Badge>}
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-400">
                          {[(s.bands ?? []).join(' · '), s.security].filter(Boolean).join(' · ') || '—'}
                        </div>
                      </td>
                      <td className="py-3 pr-4">
                        <Badge tone={meta.localTone}>
                          {s.guest_isolated ? (
                            <ShieldBan className="h-3 w-3" />
                          ) : s.local_access === 'full_lan' ? (
                            <ShieldCheck className="h-3 w-3" />
                          ) : (
                            <Lock className="h-3 w-3" />
                          )}
                          {meta.localText}
                        </Badge>
                      </td>
                      <td className="py-3 pr-4">
                        <Badge
                          tone={
                            s.internet_access === 'allowed'
                              ? 'ok'
                              : s.internet_access === 'blocked'
                                ? 'warn'
                                : 'neutral'
                          }
                        >
                          {s.internet_access === 'allowed'
                            ? 'Allowed'
                            : s.internet_access === 'blocked'
                              ? 'Air-Gapped (Blocked)'
                              : 'Unknown'}
                        </Badge>
                      </td>
                      <td className="py-3 pr-4">
                        <div className="text-slate-200 font-medium">{net?.name ?? 'Unmapped'}</div>
                        <code className="text-[11px] text-sky-300">
                          {s.vlan_id != null ? `VLAN ${s.vlan_id} · ` : ''}
                          {net?.cidr ?? '—'}
                        </code>
                      </td>
                      <td className="py-3 pr-4">
                        <div className="flex flex-wrap gap-1">
                          {(s.broadcast_role_ids ?? []).map((rid) => (
                            <button
                              key={rid}
                              type="button"
                              onClick={() => onSelectRole(rid)}
                              className="rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 font-mono text-[11px] text-sky-300 hover:border-sky-500 cursor-pointer"
                            >
                              {rid}
                            </button>
                          ))}
                        </div>
                      </td>
                      <td className="py-3 text-slate-300">
                        <code className="text-[11px] text-slate-400">{s.provider_plugin}</code>
                        <div className="text-[11px] text-slate-400">
                          {s.client_count ?? 0} active Wi-Fi client{s.client_count === 1 ? '' : 's'}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* Detailed Subnet / VLAN Containers */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        {visibleNetworks.map((net) => {
          const accent = DOMAIN_ACCENT[net.domain] ?? DOMAIN_ACCENT.it;
          const posture = postureLabel(net.internet_access);
          return (
            <section
              key={net.network_id}
              className={`rounded-xl border ${accent.border} bg-slate-900/80 shadow-sm overflow-hidden`}
            >
              <div className="border-b border-slate-800/80 px-5 py-3.5 bg-slate-950/40 flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Layers className="h-4 w-4 text-sky-400 shrink-0" />
                    <h3 className="text-sm font-bold text-slate-100">{net.name}</h3>
                    {net.vlan_id != null && <Badge tone={accent.pill}>VLAN {net.vlan_id}</Badge>}
                    {net.inferred && <Badge tone="neutral">Auto-Inferred</Badge>}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-3 text-xs text-slate-400">
                    <code className="text-sky-300 font-semibold">{net.cidr ?? 'Layer 2 Only'}</code>
                    {net.gateway_ip && (
                      <span className="inline-flex items-center gap-1">
                        <Router className="h-3 w-3 text-slate-500" /> GW {net.gateway_ip}
                      </span>
                    )}
                  </div>
                </div>
                <Badge tone={posture.tone}>
                  {net.internet_access === 'air_gapped' ? (
                    <Lock className="h-3 w-3" />
                  ) : net.internet_access === 'l2_only' ? (
                    <Radio className="h-3 w-3" />
                  ) : (
                    <Globe className="h-3 w-3" />
                  )}
                  {posture.text}
                </Badge>
              </div>

              <div className="p-4 space-y-4 text-xs">
                {net.notes && <p className="text-slate-400 leading-relaxed">{net.notes}</p>}

                {/* Attached Wireless SSIDs inside this Subnet Card */}
                {(net.ssids?.length ?? 0) > 0 && (
                  <div>
                    <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">
                      Wireless SSIDs on this Subnet ({net.ssids!.length})
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {net.ssids!.map((s) => {
                        const meta = ssidAccessMeta(s);
                        return (
                          <div
                            key={`${net.network_id}-chip-${s.ssid}-${s.provider_plugin}`}
                            className={`rounded-lg border px-2.5 py-1.5 flex items-center gap-2 ${
                              s.guest_isolated
                                ? 'border-rose-700/70 border-dashed bg-rose-950/30'
                                : s.internet_access === 'blocked'
                                  ? 'border-amber-700/70 border-dashed bg-amber-950/30'
                                  : 'border-emerald-800/70 bg-emerald-950/25'
                            }`}
                          >
                            <Wifi className="h-3.5 w-3.5 text-slate-200 shrink-0" />
                            <div>
                              <div className="font-semibold text-slate-100">{s.ssid}</div>
                              <div className="text-[10px] text-slate-400">
                                {meta.svgSub} · {s.provider_plugin}
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                {/* Modeled Devices in this L3 Segment */}
                <div>
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">
                    Modeled Devices ({net.members?.length ?? 0})
                  </div>
                  {net.members?.length ? (
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      {net.members.map((m) => {
                        const isSel = selectedRoleId === m.role_id;
                        return (
                          <button
                            key={`${net.network_id}-${m.role_id}`}
                            type="button"
                            onClick={() => onSelectRole(m.role_id)}
                            className={`text-left rounded-lg border px-3 py-2 transition-colors cursor-pointer ${
                              isSel
                                ? 'border-sky-500 bg-sky-950/40'
                                : 'border-slate-800 bg-slate-950/60 hover:border-slate-600'
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="inline-flex items-center gap-1.5 font-semibold text-slate-100 truncate">
                                <span
                                  className={`h-2 w-2 rounded-full shrink-0 ${STATUS_DOT[m.status] ?? STATUS_DOT.unknown}`}
                                />
                                <span className="truncate">{m.display_name}</span>
                              </span>
                              {m.is_multi_homed && (
                                <Badge tone="warn" className="text-[9px] px-1.5 py-0">
                                  Multi-Homed
                                </Badge>
                              )}
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                              <code className="text-sky-300">{m.ip_address ?? 'L2 / no IP'}</code>
                              {m.is_gateway && <Badge tone="info">GW</Badge>}
                              {m.is_dhcp && <Badge tone="neutral">DHCP</Badge>}
                              {m.interface_label && !m.is_gateway && (
                                <span className="text-slate-500">· {m.interface_label}</span>
                              )}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="text-slate-500">No modeled devices assigned to this segment.</p>
                  )}
                </div>

                {/* Active Observed Clients in this L3 Segment */}
                {showClients && (net.clients?.length ?? 0) > 0 && (
                  <div className="border-t border-slate-800/80 pt-3">
                    <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">
                      Active Clients on Subnet ({net.client_count})
                    </div>
                    <div className="max-h-48 overflow-y-auto rounded-lg border border-slate-800/80 bg-slate-950/50 divide-y divide-slate-800/60">
                      {net.clients!.map((c) => (
                        <div
                          key={`${net.network_id}-${c.mac_address}`}
                          className="px-3 py-1.5 flex items-center justify-between gap-2 text-[11px]"
                        >
                          <div className="min-w-0 flex items-center gap-2">
                            {c.wireless ? (
                              <Wifi className="h-3 w-3 text-sky-400 shrink-0" />
                            ) : (
                              <Network className="h-3 w-3 text-slate-500 shrink-0" />
                            )}
                            <code className="text-slate-200">{c.ip_address ?? '—'}</code>
                            <span className="text-slate-300 truncate">{c.name ?? c.mac_address}</span>
                          </div>
                          <span className="text-slate-500 shrink-0 truncate max-w-[160px]">
                            {c.ssid
                              ? c.ssid
                              : c.switch_name
                                ? `P${c.port ?? '?'}`
                                : c.mac_address}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}
