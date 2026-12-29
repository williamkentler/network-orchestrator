import { useMemo, useState } from 'react';
import { Globe, Layers, Lock, Network, Radio, Router, ShieldAlert, Wifi } from 'lucide-react';
import type { Layer3NetworkView, Layer3RouteEdge, Layer3TopologyResponse } from '../api/client';
import { Badge } from './Badge';
import { Card, EmptyState } from './Card';

const STATUS_DOT: Record<string, string> = {
  up: 'bg-emerald-500',
  degraded: 'bg-amber-500',
  down: 'bg-rose-500',
  unknown: 'bg-slate-500',
};

const DOMAIN_ACCENT: Record<string, { border: string; stroke: string; pill: 'info' | 'warn' | 'accent' | 'neutral' }> = {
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
    const totalW = Math.max(820, nets.length * (boxW + gapX) + 48);
    const totalH = 290;

    const inetPos = { x: totalW / 2 - 95, y: 18, w: 190, h: 48 };
    const rowW = nets.length * boxW + Math.max(0, nets.length - 1) * gapX;
    const startX = Math.max(24, (totalW - rowW) / 2);
    const netPos: Record<string, { x: number; y: number; w: number; h: number }> = {};

    nets.forEach((n, idx) => {
      netPos[n.network_id] = { x: startX + idx * (boxW + gapX), y: 146, w: boxW, h: boxH };
    });

    return { totalW, totalH, inetPos, netPos };
  }, [data.networks]);

  if (!data.networks?.length) {
    return (
      <EmptyState
        title="No Layer 3 networks detected yet"
        description="Declare networks in topology.yaml or let active plugins report device/client IPs."
      />
    );
  }

  const visibleNetworks = selectedNetId
    ? data.networks.filter((n) => n.network_id === selectedNetId)
    : data.networks;

  return (
    <div className="space-y-5">
      {/* Top Routing & Boundary SVG Overview */}
      <Card
        title="Layer 3 Routing, VLANs & Isolation Boundaries"
        subtitle="Click any subnet box to filter details below; multi-homed nodes span multiple subnets."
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
          <span className="text-emerald-400 font-medium">— Inter-VLAN Routed</span>
          <span className="text-amber-300 font-medium">--- Air-Gapped Mgmt Only</span>
          <span className="text-indigo-300 font-medium">··· Dual-Homed Endpoint</span>
          {(data.multi_homed_roles?.length ?? 0) > 0 && (
            <span className="inline-flex items-center gap-1 text-amber-200">
              <ShieldAlert className="h-3.5 w-3.5" />
              {data.multi_homed_roles!.length} multi-homed node(s):{' '}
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
            {(data.routes ?? []).map((edge: Layer3RouteEdge, idx: number) => {
              const isToInternet = edge.target_id === 'internet';
              const src = svgLayout.netPos[edge.source_id];
              const dst = isToInternet ? svgLayout.inetPos : svgLayout.netPos[edge.target_id];
              if (!src || !dst) return null;

              const stroke =
                edge.route_type === 'uplink' || edge.route_type === 'nat'
                  ? '#38bdf8'
                  : edge.route_type === 'routed'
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

              if (isToInternet) {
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
                      x={(x1 + x2) / 2 - 66}
                      y={midY - 9}
                      width={132}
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
                      {edge.label.length > 26 ? `${edge.label.slice(0, 25)}…` : edge.label}
                    </text>
                  </g>
                );
              }

              // Horizontal arc underneath between two subnets (air-gapped mgmt / dual-homed / inter-VLAN)
              const x1 = src.x + src.w / 2;
              const x2 = dst.x + dst.w / 2;
              const yBase = src.y + src.h;
              const arcDepth = 34 + (idx % 3) * 18;
              const midX = (x1 + x2) / 2;
              return (
                <g key={edge.edge_id}>
                  <path
                    d={`M ${x1} ${yBase} Q ${midX} ${yBase + arcDepth}, ${x2} ${yBase}`}
                    fill="none"
                    stroke={stroke}
                    strokeWidth={1.8}
                    strokeDasharray={dash}
                  />
                  <rect
                    x={midX - 78}
                    y={yBase + arcDepth * 0.5 - 9}
                    width={156}
                    height={17}
                    rx={4}
                    fill="#0f172a"
                    stroke={stroke}
                    strokeWidth={1}
                  />
                  <text
                    x={midX}
                    y={yBase + arcDepth * 0.5 + 3}
                    textAnchor="middle"
                    fill="#cbd5e1"
                    fontSize={9}
                    fontWeight={600}
                  >
                    {edge.label.length > 30 ? `${edge.label.slice(0, 29)}…` : edge.label}
                  </text>
                </g>
              );
            })}

            {/* Subnet / VLAN Nodes */}
            {data.networks.map((net) => {
              const p = svgLayout.netPos[net.network_id];
              if (!p) return null;
              const accent = DOMAIN_ACCENT[net.domain] ?? DOMAIN_ACCENT.it;
              const isSel = selectedNetId === net.network_id;
              const dimmed = selectedNetId !== null && !isSel;
              const posture = postureLabel(net.internet_access);

              return (
                <g
                  key={net.network_id}
                  opacity={dimmed ? 0.3 : 1}
                  onClick={() =>
                    setSelectedNetId((cur) => (cur === net.network_id ? null : net.network_id))
                  }
                  className="cursor-pointer transition-opacity"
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
                    {net.members?.length ?? 0} modeled · {net.client_count ?? 0} active clients
                  </text>
                </g>
              );
            })}
          </svg>
        </div>
      </Card>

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
