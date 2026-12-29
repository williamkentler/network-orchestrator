import { useMemo, useState } from 'react';
import {
  Globe,
  Layers,
  Lock,
  Network,
  Radio,
  Router,
  ShieldAlert,
  ShieldBan,
  ShieldCheck,
  Wifi,
} from 'lucide-react';
import type {
  Layer3NetworkView,
  Layer3RouteEdge,
  Layer3SsidView,
  Layer3TopologyResponse,
} from '../api/client';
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
  svgStroke: string;
  svgFill: string;
  svgSub: string;
  dashed: boolean;
} {
  if (s.guest_isolated || s.local_access === 'guest_isolated') {
    return {
      localText: 'Local LAN Blocked (Guest)',
      localTone: 'err',
      svgStroke: '#fb7185',
      svgFill: '#2b121c',
      svgSub: 'Internet Only · LAN Blocked',
      dashed: true,
    };
  }
  if (s.local_access === 'air_gapped_local_only' || s.internet_access === 'blocked') {
    return {
      localText: 'Local Segment Only',
      localTone: 'warn',
      svgStroke: '#f59e0b',
      svgFill: '#231a0e',
      svgSub: 'Air-Gapped · No Internet',
      dashed: true,
    };
  }
  return {
    localText: 'Full LAN Access',
    localTone: 'ok',
    svgStroke: '#22c55e',
    svgFill: '#0e221b',
    svgSub: 'Full LAN + Internet',
    dashed: false,
  };
}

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
  const [showClients, setShowClients] = useState(true);

  const svgLayout = useMemo(() => {
    const nets = data.networks ?? [];
    const boxW = 228;
    const boxH = 84;
    const gapX = 28;
    const ssidH = 42;
    const ssidGap = 8;
    const ssidTopGap = 16;

    const totalW = Math.max(820, nets.length * (boxW + gapX) + 48);
    const inetPos = { x: totalW / 2 - 95, y: 18, w: 190, h: 48 };
    const rowW = nets.length * boxW + Math.max(0, nets.length - 1) * gapX;
    const startX = Math.max(24, (totalW - rowW) / 2);
    const netPos: Record<string, { x: number; y: number; w: number; h: number; stackBottomY: number }> = {};

    let maxStackBottomY = 138 + boxH;
    nets.forEach((n, idx) => {
      const nSsids = n.ssids?.length ?? 0;
      const stackBottomY =
        nSsids > 0
          ? 138 + boxH + ssidTopGap + nSsids * ssidH + (nSsids - 1) * ssidGap
          : 138 + boxH;
      if (stackBottomY > maxStackBottomY) maxStackBottomY = stackBottomY;
      netPos[n.network_id] = {
        x: startX + idx * (boxW + gapX),
        y: 138,
        w: boxW,
        h: boxH,
        stackBottomY,
      };
    });

    const interSubnetRoutes = (data.routes ?? []).filter(
      (r) => r.target_id !== 'internet' && netPos[r.source_id] && netPos[r.target_id],
    );
    const busStartY = maxStackBottomY + 28;
    const laneStep = 34;
    const totalH =
      interSubnetRoutes.length > 0
        ? busStartY + (interSubnetRoutes.length - 1) * laneStep + 34
        : maxStackBottomY + 28;

    return {
      totalW,
      totalH,
      inetPos,
      netPos,
      ssidH,
      ssidGap,
      ssidTopGap,
      busStartY,
      laneStep,
    };
  }, [data.networks, data.routes]);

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
      {/* Top Routing, VLANs & Wireless SSID Isolation SVG */}
      <Card
        title="Layer 3 Routing, VLANs & Wireless SSID Boundaries"
        subtitle="Click any subnet box to filter details below. Dashed rose SSID boxes indicate Guest Isolation (no local LAN access)."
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
              onClick={() => setShowClients((v) => !v)}
              className={`rounded-lg border px-3 py-1 text-xs font-medium cursor-pointer ${
                showClients
                  ? 'border-sky-500/40 bg-sky-500/15 text-sky-300'
                  : 'border-slate-700 bg-slate-900 text-slate-400'
              }`}
            >
              Active Clients: {showClients ? 'Shown' : 'Hidden'}
            </button>
          </div>
        }
      >
        <div className="flex flex-wrap items-center gap-4 text-xs text-slate-400 mb-3">
          <span className="text-sky-400 font-medium">— Internet / NAT Uplink</span>
          <span className="text-emerald-400 font-medium">▭ Full LAN SSID</span>
          <span className="text-rose-400 font-medium">┄ Guest Isolated SSID (No Local LAN)</span>
          <span className="text-amber-300 font-medium">┄ Air-Gapped / No Internet</span>
          <span className="text-indigo-300 font-medium">··· Dual-Homed Endpoint</span>
          {(data.multi_homed_roles?.length ?? 0) > 0 && (
            <span className="inline-flex items-center gap-1 text-amber-200">
              <ShieldAlert className="h-3.5 w-3.5" />
              Multi-homed:{' '}
              <code className="text-amber-300">{data.multi_homed_roles!.join(', ')}</code>
            </span>
          )}
        </div>

        <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/90 p-3">
          <svg
            viewBox={`0 0 ${svgLayout.totalW} ${svgLayout.totalH}`}
            className="w-full min-w-[760px] h-auto block"
          >
            {/* Internet / External WAN Node */}
            <g>
              <rect
                x={svgLayout.inetPos.x}
                y={svgLayout.inetPos.y}
                width={svgLayout.inetPos.w}
                height={svgLayout.inetPos.h}
                rx={24}
                fill="#0c192d"
                stroke="#38bdf8"
                strokeWidth={1.8}
              />
              <text
                x={svgLayout.inetPos.x + svgLayout.inetPos.w / 2}
                y={svgLayout.inetPos.y + 22}
                textAnchor="middle"
                fill="#e0f2fe"
                fontSize={12}
                fontWeight={700}
              >
                Internet / External WAN
              </text>
              <text
                x={svgLayout.inetPos.x + svgLayout.inetPos.w / 2}
                y={svgLayout.inetPos.y + 38}
                textAnchor="middle"
                fill="#7dd3fc"
                fontSize={9.5}
              >
                Public Routed Upstream
              </text>
            </g>

            {/* Logical L3 Route / Boundary Edges */}
            {(() => {
              const allRoutes = data.routes ?? [];
              const internetRoutes = allRoutes.filter((r) => r.target_id === 'internet');
              const interRoutes = allRoutes.filter((r) => r.target_id !== 'internet');
              const stemOffsetTracker: Record<string, number> = {};
              const nextOffset = (nid: string) => {
                const count = stemOffsetTracker[nid] ?? 0;
                stemOffsetTracker[nid] = count + 1;
                const offsets = [0, -18, 18, -36, 36];
                return offsets[count % offsets.length];
              };

              return (
                <>
                  {internetRoutes.map((edge: Layer3RouteEdge) => {
                    const src = svgLayout.netPos[edge.source_id];
                    const dst = svgLayout.inetPos;
                    if (!src) return null;
                    const stroke = '#38bdf8';
                    const x1 = src.x + src.w / 2;
                    const y1 = src.y;
                    const x2 = dst.x + dst.w / 2;
                    const y2 = dst.y + dst.h;
                    const midY = (y1 + y2) / 2;
                    return (
                      <g key={edge.edge_id}>
                        <path
                          d={`M ${x1} ${y1} C ${x1} ${midY}, ${x2} ${midY}, ${x2} ${y2}`}
                          fill="none"
                          stroke={stroke}
                          strokeWidth={2}
                        />
                        <rect
                          x={(x1 + x2) / 2 - 74}
                          y={midY - 9}
                          width={148}
                          height={17}
                          rx={4}
                          fill="#0f172a"
                          stroke={stroke}
                          strokeWidth={1}
                        />
                        <text
                          x={(x1 + x2) / 2}
                          y={midY + 3}
                          textAnchor="middle"
                          fill="#e2e8f0"
                          fontSize={9}
                          fontWeight={600}
                        >
                          {edge.label.length > 28 ? `${edge.label.slice(0, 27)}…` : edge.label}
                        </text>
                      </g>
                    );
                  })}

                  {interRoutes.map((edge: Layer3RouteEdge, laneIdx: number) => {
                    const src = svgLayout.netPos[edge.source_id];
                    const dst = svgLayout.netPos[edge.target_id];
                    if (!src || !dst) return null;

                    const stroke =
                      edge.route_type === 'routed'
                        ? '#22c55e'
                        : edge.route_type === 'air_gapped'
                          ? '#f59e0b'
                          : '#818cf8';
                    const dash =
                      edge.route_type === 'air_gapped'
                        ? '6 4'
                        : edge.route_type === 'dual_homed'
                          ? '3 3'
                          : undefined;

                    const x1 = src.x + src.w / 2 + nextOffset(edge.source_id);
                    const y1 = src.stackBottomY;
                    const x2 = dst.x + dst.w / 2 + nextOffset(edge.target_id);
                    const y2 = dst.stackBottomY;
                    const laneY = svgLayout.busStartY + laneIdx * svgLayout.laneStep;
                    const midX = (x1 + x2) / 2;
                    const pillW = Math.min(220, Math.max(132, edge.label.length * 5.6 + 18));
                    const r = 8;
                    const dir = x2 >= x1 ? 1 : -1;
                    const pathD = [
                      `M ${x1} ${y1}`,
                      `L ${x1} ${laneY - r}`,
                      `Q ${x1} ${laneY} ${x1 + dir * r} ${laneY}`,
                      `L ${x2 - dir * r} ${laneY}`,
                      `Q ${x2} ${laneY} ${x2} ${laneY - r}`,
                      `L ${x2} ${y2}`,
                    ].join(' ');

                    return (
                      <g key={edge.edge_id}>
                        <path
                          d={pathD}
                          fill="none"
                          stroke={stroke}
                          strokeWidth={1.7}
                          strokeDasharray={dash}
                        />
                        <circle cx={x1} cy={y1} r={3} fill={stroke} />
                        <circle cx={x2} cy={y2} r={3} fill={stroke} />
                        <rect
                          x={midX - pillW / 2}
                          y={laneY - 9}
                          width={pillW}
                          height={18}
                          rx={4}
                          fill="#0f172a"
                          stroke={stroke}
                          strokeWidth={1}
                        />
                        <text
                          x={midX}
                          y={laneY + 3}
                          textAnchor="middle"
                          fill="#e2e8f0"
                          fontSize={9.2}
                          fontWeight={600}
                        >
                          {edge.label.length > 36 ? `${edge.label.slice(0, 35)}…` : edge.label}
                        </text>
                      </g>
                    );
                  })}
                </>
              );
            })()}

            {/* Subnet / VLAN Nodes + Attached Wireless SSID Sub-Boxes */}
            {data.networks.map((net) => {
              const p = svgLayout.netPos[net.network_id];
              if (!p) return null;
              const accent = DOMAIN_ACCENT[net.domain] ?? DOMAIN_ACCENT.it;
              const isSel = selectedNetId === net.network_id;
              const dimmed = selectedNetId !== null && !isSel;
              const posture = postureLabel(net.internet_access);
              const netSsids = net.ssids ?? [];

              return (
                <g key={net.network_id} opacity={dimmed ? 0.28 : 1} className="transition-opacity">
                  <g
                    onClick={() =>
                      setSelectedNetId((cur) => (cur === net.network_id ? null : net.network_id))
                    }
                    className="cursor-pointer"
                  >
                    <rect
                      x={p.x}
                      y={p.y}
                      width={p.w}
                      height={p.h}
                      rx={10}
                      fill={isSel ? '#0f172a' : '#1e293b'}
                      stroke={isSel ? '#38bdf8' : accent.stroke}
                      strokeWidth={isSel ? 2.8 : 1.6}
                    />
                    <text x={p.x + 12} y={p.y + 21} fill="#f8fafc" fontSize={11.5} fontWeight={700}>
                      {net.name.length > 26 ? `${net.name.slice(0, 25)}…` : net.name}
                    </text>
                    <text x={p.x + 12} y={p.y + 39} fill="#38bdf8" fontSize={10.5} fontWeight={600}>
                      {net.vlan_id != null ? `VLAN ${net.vlan_id} · ` : ''}
                      {net.cidr ?? 'No IPv4 Subnet (L2)'}
                    </text>
                    <text x={p.x + 12} y={p.y + 56} fill="#94a3b8" fontSize={9.5}>
                      {net.gateway_ip ? `GW ${net.gateway_ip}` : posture.text}
                    </text>
                    <text x={p.x + 12} y={p.y + 72} fill="#cbd5e1" fontSize={9.5}>
                      {net.members?.length ?? 0} modeled · {net.client_count ?? 0} clients ·{' '}
                      {netSsids.length} SSID{netSsids.length === 1 ? '' : 's'}
                    </text>
                  </g>

                  {/* Attached Wireless SSIDs hanging under this L3 Subnet */}
                  {netSsids.map((s, sIdx) => {
                    const meta = ssidAccessMeta(s);
                    const sy = p.y + p.h + 16 + sIdx * (svgLayout.ssidH + svgLayout.ssidGap);
                    const sx = p.x + 10;
                    const sw = p.w - 20;
                    return (
                      <g key={`${net.network_id}-ssid-${s.ssid}-${s.provider_plugin}`}>
                        <line
                          x1={p.x + p.w / 2}
                          y1={sIdx === 0 ? p.y + p.h : sy - svgLayout.ssidGap}
                          x2={p.x + p.w / 2}
                          y2={sy}
                          stroke={meta.svgStroke}
                          strokeWidth={1.4}
                          strokeDasharray={meta.dashed ? '4 3' : undefined}
                        />
                        <rect
                          x={sx}
                          y={sy}
                          width={sw}
                          height={svgLayout.ssidH}
                          rx={7}
                          fill={meta.svgFill}
                          stroke={meta.svgStroke}
                          strokeWidth={1.5}
                          strokeDasharray={meta.dashed ? '5 3' : undefined}
                        />
                        <text x={sx + 10} y={sy + 16} fill="#f8fafc" fontSize={10.5} fontWeight={700}>
                          📶 {s.ssid}
                        </text>
                        <text
                          x={sx + sw - 10}
                          y={sy + 16}
                          textAnchor="end"
                          fill="#94a3b8"
                          fontSize={9}
                        >
                          {s.provider_plugin}
                        </text>
                        <text x={sx + 10} y={sy + 32} fill={meta.svgStroke} fontSize={9.2} fontWeight={600}>
                          {meta.svgSub}
                          {s.client_count ? ` · ${s.client_count}c` : ''}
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
