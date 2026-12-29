import { useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowUpRight, BatteryWarning, Cable, Layers, ShieldCheck, ZoomIn, ZoomOut } from 'lucide-react';
import type { LinkSpec, TwinDeviceView } from '../api/client';
import { useLayer3Topology, useTelemetry, useTwin } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card } from '../components/Card';
import { Layer3Diagram } from '../components/Layer3Diagram';
import { TelemetryChart } from '../components/TelemetryChart';
import { formatUptime } from '../lib/format';

const STATUS_COLORS: Record<string, string> = {
  up: '#22c55e',
  degraded: '#f59e0b',
  down: '#ef4444',
  unknown: '#64748b',
};

export function TopologyPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const mapMode = searchParams.get('view') === 'layer3' ? 'layer3' : 'physical';
  const setMapMode = (mode: 'physical' | 'layer3') => {
    setSearchParams(mode === 'layer3' ? { view: 'layer3' } : {}, { replace: true });
  };

  const { data: twin, isLoading } = useTwin();
  const { data: layer3, isLoading: l3Loading } = useLayer3Topology();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [domainFilter, setDomainFilter] = useState<string>('all');
  const [showUpsOverlay, setShowUpsOverlay] = useState(true);
  const [zoom, setZoom] = useState(1);

  const selectedDevice = useMemo(
    () => twin?.devices.find((d) => d.identity.role_id === selectedId) ?? null,
    [twin, selectedId],
  );
  const selectedObs = selectedId ? twin?.observations[selectedId] : undefined;
  const selectedL3Networks = useMemo(
    () =>
      selectedId && layer3
        ? (layer3.networks ?? []).filter((n) => n.members?.some((m) => m.role_id === selectedId))
        : [],
    [selectedId, layer3],
  );

  const { data: latencySeries } = useTelemetry(selectedId ?? '', 'latency_ms', 24);

  const layout = useMemo(() => {
    if (!twin) return null;
    const allDevices = twin.devices;
    const devices =
      domainFilter === 'all'
        ? allDevices
        : allDevices.filter((d) => d.domain === domainFilter || d.domain === 'wan');
    const visibleIds = new Set(devices.map((d) => d.identity.role_id));
    const links = twin.links.filter(
      (l) => visibleIds.has(l.upstream) && visibleIds.has(l.downstream),
    );

    const childrenByUp: Record<string, string[]> = {};
    const upByChild: Record<string, string[]> = {};
    for (const l of links) {
      (childrenByUp[l.upstream] ??= []).push(l.downstream);
      (upByChild[l.downstream] ??= []).push(l.upstream);
    }

    const linkedIds = new Set<string>();
    for (const l of links) {
      linkedIds.add(l.upstream);
      linkedIds.add(l.downstream);
    }
    const isolated = devices.filter((d) => !linkedIds.has(d.identity.role_id));
    const connected = devices.filter((d) => linkedIds.has(d.identity.role_id));

    const roots = connected.filter((d) => !(upByChild[d.identity.role_id]?.length));
    const depth: Record<string, number> = {};
    const queue: [string, number][] = roots.map((r) => [r.identity.role_id, 0]);
    while (queue.length > 0) {
      const [id, dep] = queue.shift()!;
      if (depth[id] != null && depth[id] >= dep) continue;
      depth[id] = dep;
      for (const ch of childrenByUp[id] ?? []) {
        queue.push([ch, dep + 1]);
      }
    }
    for (const d of connected) {
      if (depth[d.identity.role_id] == null) depth[d.identity.role_id] = 0;
    }

    const layers: Record<number, TwinDeviceView[]> = {};
    for (const d of connected) {
      const k = depth[d.identity.role_id];
      (layers[k] ??= []).push(d);
    }
    const layerKeys = Object.keys(layers)
      .map(Number)
      .sort((a, b) => a - b);

    const nodeW = 178;
    const nodeH = 60;
    const colGap = 24;
    const rowGap = 94;
    const maxRowLen = Math.max(...layerKeys.map((k) => layers[k].length), 1);
    const mainWidth = Math.max(820, maxRowLen * (nodeW + colGap) + 48);
    const isoWidth = isolated.length > 0 ? 230 : 0;
    const totalW = mainWidth + isoWidth + 24;
    const totalH = Math.max(400, layerKeys.length * rowGap + 80, isolated.length * 86 + 96);

    const pos: Record<string, { x: number; y: number }> = {};
    layerKeys.forEach((k, rowIdx) => {
      const row = layers[k];
      const rowW = row.length * nodeW + (row.length - 1) * colGap;
      const startX = Math.max(24, (mainWidth - rowW) / 2);
      const y = 32 + rowIdx * rowGap;
      row.forEach((d, idx) => {
        pos[d.identity.role_id] = { x: startX + idx * (nodeW + colGap), y };
      });
    });

    isolated.forEach((d, idx) => {
      pos[d.identity.role_id] = { x: mainWidth + 26, y: 56 + idx * 84 };
    });

    return {
      devices,
      links,
      isolated,
      pos,
      nodeW,
      nodeH,
      mainWidth,
      isoWidth,
      totalW,
      totalH,
    };
  }, [twin, domainFilter]);

  const highlighted = useMemo(() => {
    const set = new Set<string>();
    if (!selectedDevice) return set;
    set.add(selectedDevice.identity.role_id);
    for (const d of selectedDevice.downstream_role_ids ?? []) set.add(d);
    return set;
  }, [selectedDevice]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-100">Network Maps</h1>
          <p className="mt-0.5 text-sm text-slate-400">
            {mapMode === 'physical'
              ? 'Physical (L1/L2) uplinks, link speeds, UPS coverage, and downstream blast radius.'
              : 'Logical Layer 3 subnets, VLAN boundaries, wireless SSIDs (incl. Guest Isolation), and multi-homed nodes.'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Physical vs Layer 3 View Switcher */}
          <div className="inline-flex rounded-lg border border-slate-700 bg-slate-900 p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setMapMode('physical')}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-semibold cursor-pointer transition-colors ${
                mapMode === 'physical'
                  ? 'bg-sky-500/20 text-sky-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              <Cable className="h-3.5 w-3.5" /> Physical (L1/L2)
            </button>
            <button
              type="button"
              onClick={() => setMapMode('layer3')}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-semibold cursor-pointer transition-colors ${
                mapMode === 'layer3'
                  ? 'bg-sky-500/20 text-sky-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              <Layers className="h-3.5 w-3.5" /> Layer 3 &amp; Wireless (VLANs / SSIDs)
            </button>
          </div>

          {mapMode === 'physical' && (
            <>
              <select
                value={domainFilter}
                onChange={(e) => setDomainFilter(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200"
              >
                <option value="all">All Domains</option>
                <option value="it">IT Fabric (+ WAN)</option>
                <option value="av_conventional">Conventional AV</option>
                <option value="av_milan">Milan / AVB</option>
                <option value="power">Power / UPS</option>
              </select>

              <button
                type="button"
                onClick={() => setShowUpsOverlay((v) => !v)}
                className={`rounded-lg border px-3 py-1.5 text-xs font-medium cursor-pointer ${
                  showUpsOverlay
                    ? 'border-amber-600/60 bg-amber-950/50 text-amber-200'
                    : 'border-slate-700 bg-slate-900 text-slate-400'
                }`}
              >
                UPS Overlay: {showUpsOverlay ? 'ON' : 'OFF'}
              </button>

              <div className="inline-flex items-center rounded-lg border border-slate-700 bg-slate-900">
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.max(0.7, Number((z - 0.15).toFixed(2))))}
                  className="p-1.5 text-slate-300 hover:bg-slate-800 rounded-l-lg cursor-pointer"
                  title="Zoom out"
                >
                  <ZoomOut className="h-3.5 w-3.5" />
                </button>
                <span className="px-2 text-xs text-slate-400">{Math.round(zoom * 100)}%</span>
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.min(1.6, Number((z + 0.15).toFixed(2))))}
                  className="p-1.5 text-slate-300 hover:bg-slate-800 rounded-r-lg cursor-pointer"
                  title="Zoom in"
                >
                  <ZoomIn className="h-3.5 w-3.5" />
                </button>
              </div>
            </>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
        <div className={selectedDevice ? 'xl:col-span-8' : 'xl:col-span-12'}>
          {mapMode === 'layer3' ? (
            l3Loading || !layer3 ? (
              <Card>
                <div className="py-16 text-center text-sm text-slate-500">
                  Building Layer 3 subnet &amp; VLAN diagram…
                </div>
              </Card>
            ) : (
              <Layer3Diagram
                data={layer3}
                selectedRoleId={selectedId}
                onSelectRole={(rid) => setSelectedId((cur) => (cur === rid ? null : rid))}
              />
            )
          ) : (
          <Card>
            <div className="flex flex-wrap items-center gap-4 text-xs text-slate-400 mb-3">
              <span className="inline-flex items-center gap-1.5">
                <i className="h-2.5 w-2.5 rounded-full bg-emerald-500 inline-block" /> Up
              </span>
              <span className="inline-flex items-center gap-1.5">
                <i className="h-2.5 w-2.5 rounded-full bg-amber-500 inline-block" /> Degraded
              </span>
              <span className="inline-flex items-center gap-1.5">
                <i className="h-2.5 w-2.5 rounded-full bg-rose-500 inline-block" /> Down
              </span>
              <span className="inline-flex items-center gap-1.5">
                <i className="h-2.5 w-2.5 rounded-full bg-slate-500 inline-block" /> Passive / Unprobed
              </span>
              <span className="text-amber-300 font-medium">--- Fragile Link (Powerline / Legacy)</span>
              <span className="text-sky-400 font-medium">— Fibre / Managed</span>
            </div>

            {isLoading || !layout || !twin ? (
              <div className="py-16 text-center text-sm text-slate-500">Loading topology graph…</div>
            ) : (
              <div className="overflow-auto rounded-lg border border-slate-800 bg-slate-950/90 p-3">
                <svg
                  viewBox={`0 0 ${layout.totalW} ${layout.totalH}`}
                  style={{ width: `${Math.round(zoom * 100)}%`, minWidth: '780px' }}
                  className="block h-auto"
                >
                  {layout.isolated.length > 0 && (
                    <g>
                      <rect
                        x={layout.mainWidth + 10}
                        y={18}
                        width={layout.isoWidth}
                        height={layout.isolated.length * 84 + 54}
                        rx={10}
                        fill="none"
                        stroke="#334155"
                        strokeDasharray="6 4"
                      />
                      <text
                        x={layout.mainWidth + 24}
                        y={40}
                        fill="#94a3b8"
                        fontSize={11}
                        fontWeight={600}
                      >
                        SEPARATE / ISOLATED FABRICS
                      </text>
                    </g>
                  )}

                  {/* Links */}
                  {layout.links.map((l: LinkSpec) => {
                    const a = layout.pos[l.upstream];
                    const b = layout.pos[l.downstream];
                    if (!a || !b) return null;
                    const x1 = a.x + layout.nodeW / 2;
                    const y1 = a.y + layout.nodeH;
                    const x2 = b.x + layout.nodeW / 2;
                    const y2 = b.y;
                    const midY = (y1 + y2) / 2;
                    const fragile = l.medium === 'powerline' || l.medium === 'legacy_cat5';
                    const fibre = l.medium === 'os2_fibre' || l.medium === 'om_fibre';
                    const stroke = fragile ? '#f59e0b' : fibre ? '#38bdf8' : '#475569';
                    const dimmed =
                      selectedId != null &&
                      !(highlighted.has(l.upstream) && highlighted.has(l.downstream));

                    const dObs = twin.observations[l.downstream];
                    const speed =
                      dObs?.uplink?.link_speed_mbps ??
                      (dObs?.metrics?.link_speed_mbps as number | undefined);
                    let lbl = '';
                    if (fragile) lbl = `⚠ ${l.medium.toUpperCase()}${speed ? ` · ${speed}M` : ''}`;
                    else if (speed) lbl = `${speed}M`;
                    else if (fibre) lbl = 'OS2 Fibre';

                    return (
                      <g key={l.link_id} opacity={dimmed ? 0.18 : 1}>
                        <path
                          d={`M ${x1} ${y1} C ${x1} ${midY}, ${x2} ${midY}, ${x2} ${y2}`}
                          fill="none"
                          stroke={stroke}
                          strokeWidth={fragile ? 2.6 : 1.8}
                          strokeDasharray={fragile ? '7 4' : undefined}
                        />
                        {lbl && (
                          <g>
                            <rect
                              x={(x1 + x2) / 2 - 54}
                              y={midY - 11}
                              width={108}
                              height={18}
                              rx={4}
                              fill="#0f172a"
                              stroke={stroke}
                              strokeWidth={1}
                            />
                            <text
                              x={(x1 + x2) / 2}
                              y={midY + 1}
                              textAnchor="middle"
                              fill={fragile ? '#fde68a' : '#cbd5e1'}
                              fontSize={9.5}
                              fontWeight={600}
                            >
                              {lbl}
                            </text>
                          </g>
                        )}
                      </g>
                    );
                  })}

                  {/* Nodes */}
                  {layout.devices.map((d) => {
                    const id = d.identity.role_id;
                    const p = layout.pos[id];
                    if (!p) return null;
                    const obs = twin.observations[id];
                    const status = obs?.status ?? 'unknown';
                    const col = STATUS_COLORS[status] ?? '#64748b';
                    const isSel = selectedId === id;
                    const dimmed = selectedId != null && !highlighted.has(id);
                    const isCrit =
                      ['gateway', 'core_switch', 'controller', 'wan_modem'].includes(d.role) ||
                      (d.critical_tags?.length ?? 0) > 0;
                    const noUps =
                      showUpsOverlay && isCrit && d.location !== 'external' && !d.ups_protected;

                    const sub: string[] = [];
                    if (obs?.latency_ms != null) sub.push(`${obs.latency_ms}ms`);
                    if (obs?.uptime_seconds != null) sub.push(formatUptime(obs.uptime_seconds));
                    if (obs?.client_count != null) sub.push(`${obs.client_count}c`);
                    if (noUps) sub.push('No UPS');

                    const title =
                      d.identity.display_name.length > 22
                        ? `${d.identity.display_name.slice(0, 21)}…`
                        : d.identity.display_name;

                    return (
                      <g
                        key={id}
                        opacity={dimmed ? 0.22 : 1}
                        onClick={() => setSelectedId((cur) => (cur === id ? null : id))}
                        className="cursor-pointer transition-opacity"
                      >
                        <rect
                          x={p.x}
                          y={p.y}
                          width={layout.nodeW}
                          height={layout.nodeH}
                          rx={9}
                          fill={isSel ? '#0f172a' : '#1e293b'}
                          stroke={isSel ? '#38bdf8' : col}
                          strokeWidth={isSel ? 2.8 : 1.6}
                        />
                        <circle cx={p.x + 14} cy={p.y + 20} r={4.5} fill={col} />
                        <text
                          x={p.x + 25}
                          y={p.y + 23}
                          fill="#f8fafc"
                          fontSize={11.5}
                          fontWeight={600}
                        >
                          {title}
                        </text>
                        <text
                          x={p.x + 14}
                          y={p.y + 43}
                          fill={noUps ? '#fde68a' : '#94a3b8'}
                          fontSize={9.5}
                        >
                          {sub.join(' · ') || d.role}
                        </text>
                      </g>
                    );
                  })}
                </svg>
              </div>
            )}
          </Card>
          )}
        </div>

        {/* Inspector Drawer */}
        {selectedDevice && (
          <div className="xl:col-span-4 space-y-4">
            <Card
              title={selectedDevice.identity.display_name}
              subtitle={selectedDevice.identity.role_id}
              action={
                <Link
                  to={`/devices/${encodeURIComponent(selectedDevice.identity.role_id)}`}
                  className="inline-flex items-center gap-1 rounded-lg bg-sky-500/15 border border-sky-500/40 px-2.5 py-1 text-xs font-semibold text-sky-300 hover:bg-sky-500/25"
                >
                  Inspect <ArrowUpRight className="h-3.5 w-3.5" />
                </Link>
              }
            >
              <div className="space-y-4 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge value={selectedObs?.status ?? 'unknown'} />
                  <Badge value={selectedObs?.assurance ?? 'inferred'} />
                  <Badge tone="neutral">{selectedDevice.driver_name}</Badge>
                  {selectedDevice.ups_protected ? (
                    <Badge tone="ok">
                      <ShieldCheck className="h-3 w-3" /> UPS Protected
                    </Badge>
                  ) : (
                    <Badge tone="warn">
                      <BatteryWarning className="h-3 w-3" /> Mains Only
                    </Badge>
                  )}
                </div>

                <dl className="grid grid-cols-2 gap-2.5 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                  <div>
                    <dt className="text-slate-500">Role</dt>
                    <dd className="text-slate-200 font-medium">{selectedDevice.role}</dd>
                  </div>
                  <div>
                    <dt className="text-slate-500">Domain / Zone</dt>
                    <dd className="text-slate-200 font-medium">
                      {selectedDevice.domain} · {selectedDevice.location}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-slate-500">Management IP</dt>
                    <dd className="text-slate-200 font-mono">
                      {selectedDevice.management_ip ?? '—'}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-slate-500">Uptime</dt>
                    <dd className="text-slate-200 font-medium">
                      {formatUptime(selectedObs?.uptime_seconds)}
                    </dd>
                  </div>
                </dl>

                {selectedL3Networks.length > 0 && (
                  <div>
                    <div className="font-semibold text-slate-200 mb-1.5">
                      Layer 3 Networks ({selectedL3Networks.length})
                    </div>
                    <div className="space-y-1">
                      {selectedL3Networks.map((net) => {
                        const member = net.members?.find((m) => m.role_id === selectedId);
                        return (
                          <div
                            key={net.network_id}
                            className="flex items-center justify-between rounded-md border border-slate-800 bg-slate-950/70 px-2.5 py-1.5"
                          >
                            <span className="text-slate-200 font-medium">
                              {net.vlan_id != null ? `VLAN ${net.vlan_id} · ` : ''}
                              {net.name}
                            </span>
                            <code className="text-sky-300">{member?.ip_address ?? net.cidr ?? 'L2'}</code>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                <div>
                  <div className="font-semibold text-slate-200 mb-1.5">
                    Downstream Blast Radius ({selectedDevice.downstream_role_ids?.length ?? 0})
                  </div>
                  {selectedDevice.downstream_role_ids?.length ? (
                    <div className="flex flex-wrap gap-1.5">
                      {selectedDevice.downstream_role_ids.map((rid) => (
                        <button
                          key={rid}
                          type="button"
                          onClick={() => setSelectedId(rid)}
                          className="rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-300 hover:border-sky-500/60 hover:text-sky-300 cursor-pointer"
                        >
                          {rid}
                        </button>
                      ))}
                    </div>
                  ) : (
                    <p className="text-slate-500">Leaf node — no downstream devices depend on this node.</p>
                  )}
                </div>

                {latencySeries && latencySeries.points.length > 0 && (
                  <TelemetryChart
                    metric="latency_ms"
                    points={latencySeries.points}
                    resolution={latencySeries.resolution}
                    height={115}
                  />
                )}

                {selectedDevice.notes && (
                  <p className="text-slate-400 leading-relaxed border-t border-slate-800 pt-3">
                    {selectedDevice.notes}
                  </p>
                )}
              </div>
            </Card>
          </div>
        )}
      </div>
    </div>
  );
}
