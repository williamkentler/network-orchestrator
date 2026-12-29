import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Check, Copy, RefreshCw, Search } from 'lucide-react';
import type { DiscoveredDevice } from '../api/client';
import { useDiscovery, useRunDiscoveryScan } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';
import { formatRelativeTime } from '../lib/format';

function buildTopologyYamlSnippet(d: DiscoveredDevice): string {
  const slug = (d.hostname || d.vendor || 'device')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 28);
  return [
    `- identity:`,
    `    role_id: ${slug || 'lan-device'}`,
    `    display_name: "${d.hostname || d.vendor || d.mac_address}"`,
    `    hardware:`,
    `      vendor: "${d.vendor || 'Unknown'}"`,
    `      mac_address: "${d.mac_address}"`,
    `  role: critical_endpoint`,
    `  domain: it`,
    ...(d.ip_address ? [`  management_ip: "${d.ip_address}"`] : []),
    `  driver:`,
    `    name: passive`,
  ].join('\n');
}

export function DiscoveryPage() {
  const { data: disc, isLoading } = useDiscovery();
  const scanMut = useRunDiscoveryScan();
  const [filter, setFilter] = useState<'unmodeled' | 'all'>('unmodeled');
  const [query, setQuery] = useState('');
  const [copiedMac, setCopiedMac] = useState<string | null>(null);

  const devices = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (disc?.devices ?? []).filter((d) => {
      if (filter === 'unmodeled' && d.is_modeled) return false;
      if (!q) return true;
      return (
        d.mac_address.toLowerCase().includes(q) ||
        (d.ip_address ?? '').toLowerCase().includes(q) ||
        (d.hostname ?? '').toLowerCase().includes(q) ||
        (d.vendor ?? '').toLowerCase().includes(q) ||
        (d.http_title ?? '').toLowerCase().includes(q) ||
        (d.snmp_sys_descr ?? '').toLowerCase().includes(q)
      );
    });
  }, [disc, filter, query]);

  const copySnippet = (d: DiscoveredDevice) => {
    void navigator.clipboard.writeText(buildTopologyYamlSnippet(d));
    setCopiedMac(d.mac_address);
    setTimeout(() => setCopiedMac(null), 2000);
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-100">LAN Discovery &amp; Unmodeled Devices</h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Correlates controller client tables, local ARP, OUI vendor prefixes, and RFC 1918 HTTP/SNMP banners.
          </p>
        </div>

        <button
          type="button"
          onClick={() => scanMut.mutate()}
          disabled={scanMut.isPending || disc?.discovery_in_progress}
          className="inline-flex items-center gap-2 rounded-lg bg-sky-500/20 border border-sky-500/40 px-3.5 py-2 text-xs font-semibold text-sky-300 hover:bg-sky-500/30 disabled:opacity-50 cursor-pointer"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${scanMut.isPending || disc?.discovery_in_progress ? 'animate-spin' : ''}`}
          />
          {scanMut.isPending || disc?.discovery_in_progress ? 'Scanning LAN…' : 'Scan LAN Now'}
        </button>
      </div>

      <Card
        title={`${disc?.total ?? 0} Discovered · ${disc?.unmodeled_count ?? 0} Unmodeled`}
        subtitle={`Last scan: ${formatRelativeTime(disc?.last_discovery_at)}`}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="h-3.5 w-3.5 text-slate-500 absolute left-2.5 top-2.5" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search MAC, IP, OUI, banner…"
                className="rounded-lg border border-slate-700 bg-slate-950 pl-8 pr-3 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 w-56"
              />
            </div>
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setFilter('unmodeled')}
                className={`rounded-md px-2.5 py-1 font-medium cursor-pointer ${
                  filter === 'unmodeled'
                    ? 'bg-amber-500/20 text-amber-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Unmodeled ({disc?.unmodeled_count ?? 0})
              </button>
              <button
                type="button"
                onClick={() => setFilter('all')}
                className={`rounded-md px-2.5 py-1 font-medium cursor-pointer ${
                  filter === 'all'
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                All ({disc?.total ?? 0})
              </button>
            </div>
          </div>
        }
      >
        {isLoading ? (
          <div className="py-12 text-center text-sm text-slate-500">Loading discovery results…</div>
        ) : devices.length === 0 ? (
          <EmptyState
            title="No matching discovered devices"
            description='Click "Scan LAN Now" to run an active RFC 1918 discovery sweep.'
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="pb-2.5 pr-4 font-semibold">Twin Status</th>
                  <th className="pb-2.5 pr-4 font-semibold">MAC / Vendor (OUI)</th>
                  <th className="pb-2.5 pr-4 font-semibold">IP / Hostname</th>
                  <th className="pb-2.5 pr-4 font-semibold">Switch / AP Port</th>
                  <th className="pb-2.5 pr-4 font-semibold">HTTP / SNMP Banners</th>
                  <th className="pb-2.5 font-semibold">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {devices.map((d) => {
                  const loc = d.switch_name
                    ? `${d.switch_name} P${d.switch_port ?? '?'}`
                    : d.ap_name
                      ? `${d.ap_name} (${d.ssid ?? 'Wi-Fi'})`
                      : 'Local ARP';
                  const info: string[] = [];
                  if (d.http_title) info.push(`HTTP: "${d.http_title}"`);
                  if (d.http_server) info.push(`Server: ${d.http_server}`);
                  if (d.snmp_sys_descr) info.push(`SNMP: ${d.snmp_sys_descr}`);
                  if (d.open_ports?.length) info.push(`Ports: ${d.open_ports.join(',')}`);

                  return (
                    <tr key={d.mac_address} className="hover:bg-slate-800/35">
                      <td className="py-3 pr-4">
                        {d.is_modeled && d.modeled_role_id ? (
                          <Link to={`/devices/${encodeURIComponent(d.modeled_role_id)}`}>
                            <Badge tone="info">{d.modeled_role_id}</Badge>
                          </Link>
                        ) : (
                          <Badge value="unmodeled" />
                        )}
                      </td>
                      <td className="py-3 pr-4">
                        <code className="text-slate-200">{d.mac_address}</code>
                        <div className="text-[11px] text-slate-400">{d.vendor}</div>
                      </td>
                      <td className="py-3 pr-4">
                        <div className="font-mono text-slate-200">{d.ip_address ?? '—'}</div>
                        <div className="text-[11px] text-slate-400">{d.hostname ?? ''}</div>
                      </td>
                      <td className="py-3 pr-4 text-slate-300">{loc}</td>
                      <td className="py-3 pr-4 text-slate-400 max-w-md">
                        <div>{info.join(' · ') || '—'}</div>
                        <div className="text-[10px] text-slate-500 mt-0.5">
                          Sources: {(d.sources ?? []).join(', ')}
                        </div>
                      </td>
                      <td className="py-3">
                        {!d.is_modeled && (
                          <button
                            type="button"
                            onClick={() => copySnippet(d)}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-300 hover:border-sky-500/60 hover:text-sky-300 cursor-pointer"
                            title="Copy topology.yaml snippet"
                          >
                            {copiedMac === d.mac_address ? (
                              <>
                                <Check className="h-3 w-3 text-emerald-400" /> Copied
                              </>
                            ) : (
                              <>
                                <Copy className="h-3 w-3" /> Copy YAML
                              </>
                            )}
                          </button>
                        )}
                      </td>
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
