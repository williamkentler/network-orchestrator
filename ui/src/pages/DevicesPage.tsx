import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { BatteryWarning, Search, ShieldCheck } from 'lucide-react';
import { useTwin } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';
import { formatUptime } from '../lib/format';

export function DevicesPage() {
  const { data: twin, isLoading } = useTwin();
  const [query, setQuery] = useState('');
  const [domain, setDomain] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');

  const rows = useMemo(() => {
    if (!twin) return [];
    const q = query.trim().toLowerCase();
    return twin.devices.filter((d) => {
      const obs = twin.observations[d.identity.role_id];
      const st = obs?.status ?? 'unknown';
      if (domain !== 'all' && d.domain !== domain) return false;
      if (statusFilter !== 'all' && st !== statusFilter) return false;
      if (!q) return true;
      return (
        d.identity.role_id.toLowerCase().includes(q) ||
        d.identity.display_name.toLowerCase().includes(q) ||
        (d.management_ip ?? '').toLowerCase().includes(q) ||
        (d.identity.hardware?.mac_address ?? '').toLowerCase().includes(q) ||
        d.driver_name.toLowerCase().includes(q)
      );
    });
  }, [twin, query, domain, statusFilter]);

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold text-slate-100">Observed Digital Twin — Devices</h1>
        <p className="mt-0.5 text-sm text-slate-400">
          Every modeled network device, its live status, assurance level, power protection, and driver.
        </p>
      </div>

      <Card
        action={
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="h-3.5 w-3.5 text-slate-500 absolute left-2.5 top-2.5" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search role, name, IP, MAC…"
                className="rounded-lg border border-slate-700 bg-slate-950 pl-8 pr-3 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 w-56"
              />
            </div>
            <select
              value={domain}
              onChange={(e) => setDomain(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
            >
              <option value="all">All Domains</option>
              <option value="it">IT</option>
              <option value="wan">WAN</option>
              <option value="av_conventional">Conventional AV</option>
              <option value="av_milan">Milan / AVB</option>
              <option value="power">Power</option>
            </select>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
            >
              <option value="all">All Statuses</option>
              <option value="up">Up</option>
              <option value="degraded">Degraded</option>
              <option value="down">Down</option>
              <option value="unknown">Passive / Unknown</option>
            </select>
          </div>
        }
        title={`Devices (${rows.length})`}
      >
        {isLoading ? (
          <div className="py-12 text-center text-sm text-slate-500">Loading devices…</div>
        ) : rows.length === 0 ? (
          <EmptyState title="No devices match your filters" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="pb-2.5 pr-4 font-semibold">Device</th>
                  <th className="pb-2.5 pr-4 font-semibold">Status & Assurance</th>
                  <th className="pb-2.5 pr-4 font-semibold">Domain / Role</th>
                  <th className="pb-2.5 pr-4 font-semibold">IP / Driver</th>
                  <th className="pb-2.5 pr-4 font-semibold">UPS</th>
                  <th className="pb-2.5 pr-4 font-semibold">Uptime</th>
                  <th className="pb-2.5 font-semibold">Live Telemetry</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {rows.map((d) => {
                  const obs = twin?.observations[d.identity.role_id];
                  const speed =
                    obs?.uplink?.link_speed_mbps ??
                    (obs?.metrics?.link_speed_mbps as number | undefined);
                  const cpu = obs?.system?.cpu_pct ?? (obs?.metrics?.cpu_util as number | undefined);
                  const mem =
                    obs?.system?.memory_pct ?? (obs?.metrics?.mem_util as number | undefined);
                  const details: string[] = [];
                  if (speed != null) details.push(`${speed} Mbps`);
                  if (cpu != null) details.push(`CPU ${cpu}% / Mem ${mem ?? '?'}%`);
                  if (obs?.client_count != null) details.push(`${obs.client_count} clients`);
                  if (obs?.latency_ms != null) details.push(`${obs.latency_ms} ms`);

                  return (
                    <tr key={d.identity.role_id} className="hover:bg-slate-800/35">
                      <td className="py-3 pr-4">
                        <Link
                          to={`/devices/${encodeURIComponent(d.identity.role_id)}`}
                          className="font-semibold text-sky-300 hover:underline block"
                        >
                          {d.identity.display_name}
                        </Link>
                        <code className="text-[11px] text-slate-500">{d.identity.role_id}</code>
                      </td>
                      <td className="py-3 pr-4">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge value={obs?.status ?? 'unknown'} />
                          <Badge value={obs?.assurance ?? 'inferred'} />
                        </div>
                      </td>
                      <td className="py-3 pr-4 text-slate-300">
                        <div>{d.role.replace(/_/g, ' ')}</div>
                        <div className="text-[11px] text-slate-500">
                          {d.domain} · {d.location}
                        </div>
                      </td>
                      <td className="py-3 pr-4">
                        <div className="font-mono text-slate-200">{d.management_ip ?? '—'}</div>
                        <div className="text-[11px] text-slate-500">plugin: {d.driver_name}</div>
                      </td>
                      <td className="py-3 pr-4">
                        {d.ups_protected ? (
                          <span className="inline-flex items-center gap-1 text-emerald-400">
                            <ShieldCheck className="h-3.5 w-3.5" /> Yes
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-slate-500">
                            <BatteryWarning className="h-3.5 w-3.5 text-amber-400/70" /> Mains
                          </span>
                        )}
                      </td>
                      <td className="py-3 pr-4 text-slate-300">
                        {formatUptime(obs?.uptime_seconds)}
                      </td>
                      <td className="py-3 text-slate-400">{details.join(' · ') || '—'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
