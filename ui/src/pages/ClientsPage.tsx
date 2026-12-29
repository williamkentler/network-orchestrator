import { useMemo, useState } from 'react';
import { Cable, Search, Wifi } from 'lucide-react';
import { useClients } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';
import { formatUptime } from '../lib/format';

export function ClientsPage() {
  const { data: clients, isLoading } = useClients();
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<'all' | 'wired' | 'wireless'>('all');

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (clients ?? []).filter((c) => {
      if (mode === 'wired' && c.wireless) return false;
      if (mode === 'wireless' && !c.wireless) return false;
      if (!q) return true;
      return (
        c.mac_address.toLowerCase().includes(q) ||
        (c.ip_address ?? '').toLowerCase().includes(q) ||
        (c.name ?? '').toLowerCase().includes(q) ||
        (c.ssid ?? '').toLowerCase().includes(q) ||
        (c.switch_name ?? '').toLowerCase().includes(q) ||
        (c.ap_name ?? '').toLowerCase().includes(q)
      );
    });
  }, [clients, query, mode]);

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold text-slate-100">Active Clients</h1>
        <p className="mt-0.5 text-sm text-slate-400">
          Wired and wireless endpoints field-merged across all active controller &amp; router plugins.
        </p>
      </div>

      <Card
        title={`Connected Clients (${filtered.length})`}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="h-3.5 w-3.5 text-slate-500 absolute left-2.5 top-2.5" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search hostname, IP, MAC, SSID…"
                className="rounded-lg border border-slate-700 bg-slate-950 pl-8 pr-3 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 w-60"
              />
            </div>
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
              {(['all', 'wired', 'wireless'] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setMode(m)}
                  className={`rounded-md px-2.5 py-1 capitalize font-medium cursor-pointer ${
                    mode === m ? 'bg-sky-500/20 text-sky-300' : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {m}
                </button>
              ))}
            </div>
          </div>
        }
      >
        {isLoading ? (
          <div className="py-12 text-center text-sm text-slate-500">Loading active clients…</div>
        ) : filtered.length === 0 ? (
          <EmptyState title="No active clients match your filters" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="pb-2.5 pr-4 font-semibold">Client</th>
                  <th className="pb-2.5 pr-4 font-semibold">Type</th>
                  <th className="pb-2.5 pr-4 font-semibold">IP / MAC</th>
                  <th className="pb-2.5 pr-4 font-semibold">Attachment Point</th>
                  <th className="pb-2.5 pr-4 font-semibold">VLAN</th>
                  <th className="pb-2.5 pr-4 font-semibold">Uptime</th>
                  <th className="pb-2.5 font-semibold">Source</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {filtered.map((c) => (
                  <tr key={c.mac_address} className="hover:bg-slate-800/35">
                    <td className="py-2.5 pr-4 font-medium text-slate-200">{c.name ?? 'Unnamed'}</td>
                    <td className="py-2.5 pr-4">
                      {c.wireless ? (
                        <Badge tone="info">
                          <Wifi className="h-3 w-3" /> Wi-Fi
                        </Badge>
                      ) : (
                        <Badge tone="neutral">
                          <Cable className="h-3 w-3" /> Wired
                        </Badge>
                      )}
                    </td>
                    <td className="py-2.5 pr-4 font-mono">
                      <div className="text-slate-200">{c.ip_address ?? '—'}</div>
                      <div className="text-[11px] text-slate-500">{c.mac_address}</div>
                    </td>
                    <td className="py-2.5 pr-4 text-slate-300">
                      {c.wireless
                        ? `${c.ap_name ?? 'AP'}${c.ssid ? ` · ${c.ssid}` : ''}${c.signal_level != null ? ` (${c.signal_level} dBm)` : ''}`
                        : c.switch_name
                          ? `${c.switch_name} · Port ${c.port ?? '?'}`
                          : '—'}
                    </td>
                    <td className="py-2.5 pr-4 text-slate-400">{c.vlan_id ?? '—'}</td>
                    <td className="py-2.5 pr-4 text-slate-400">{formatUptime(c.uptime_seconds)}</td>
                    <td className="py-2.5">
                      <code className="text-[11px] text-slate-400">{c.source_plugin}</code>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
