import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, Download, FileCode } from 'lucide-react';
import { api, type FaultSnapshot } from '../api/client';
import { useIncidents } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';
import { formatRelativeTime, formatTimestamp } from '../lib/format';

export function IncidentsPage() {
  const [hours, setHours] = useState(168);
  const [category, setCategory] = useState('');
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [snapshots, setSnapshots] = useState<Record<string, FaultSnapshot | 'loading' | 'error'>>({});

  const { data: incidents, isLoading } = useIncidents({
    hours,
    limit: 150,
    ...(category ? { category } : {}),
  });

  const toggleSnapshot = async (incidentId: string) => {
    if (expandedId === incidentId) {
      setExpandedId(null);
      return;
    }
    setExpandedId(incidentId);
    if (!snapshots[incidentId]) {
      setSnapshots((prev) => ({ ...prev, [incidentId]: 'loading' }));
      try {
        const snap = await api.incidentSnapshot(incidentId);
        setSnapshots((prev) => ({ ...prev, [incidentId]: snap }));
      } catch {
        setSnapshots((prev) => ({ ...prev, [incidentId]: 'error' }));
      }
    }
  };

  const downloadFixture = async (incidentId: string) => {
    const fixture = await api.exportFixture(incidentId);
    const blob = new Blob([JSON.stringify(fixture, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `netorch-fixture-${incidentId}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-100">Incidents &amp; Black-Box Flight Recorder</h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Outages, unexpected reboots, power events, and secret-scrubbed raw API fault snapshots.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200"
          >
            <option value="">All Categories</option>
            <option value="state_transition">State Transitions</option>
            <option value="segmentation">Segmentation</option>
            <option value="uptime_reset">Unexpected Reboots</option>
            <option value="power_event">Power Events</option>
            <option value="driver_error">Driver Errors</option>
          </select>

          <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-xs">
            {[
              { label: '24h', val: 24 },
              { label: '7d', val: 168 },
              { label: '30d', val: 720 },
            ].map((opt) => (
              <button
                key={opt.val}
                type="button"
                onClick={() => setHours(opt.val)}
                className={`rounded-md px-2.5 py-1 font-medium cursor-pointer ${
                  hours === opt.val ? 'bg-sky-500/20 text-sky-300' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <Card title={`Recorded Incidents (${incidents?.length ?? 0})`}>
        {isLoading ? (
          <div className="py-12 text-center text-sm text-slate-500">Loading incident history…</div>
        ) : !incidents?.length ? (
          <EmptyState
            title="No incidents recorded in this window"
            description="When outages, reboots, power events, or driver faults occur, they are captured here automatically."
          />
        ) : (
          <div className="divide-y divide-slate-800/80">
            {incidents.map((inc) => {
              const isOpen = expandedId === inc.incident_id;
              const snap = snapshots[inc.incident_id];

              return (
                <div key={inc.incident_id} className="py-4 first:pt-0 last:pb-0 space-y-2">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge value={inc.severity} />
                      <Badge tone="neutral">{inc.category.replace(/_/g, ' ')}</Badge>
                      <span className="text-sm font-semibold text-slate-100">{inc.title}</span>
                    </div>
                    <div className="text-xs text-slate-400">
                      {formatTimestamp(inc.ts)} ({formatRelativeTime(inc.ts)})
                    </div>
                  </div>

                  <p className="text-xs text-slate-300 leading-relaxed">{inc.plain_english_summary}</p>

                  {inc.suggested_next_check && (
                    <p className="text-xs text-sky-300">
                      <span className="font-semibold">Suggested check:</span> {inc.suggested_next_check}
                    </p>
                  )}

                  <div className="flex flex-wrap items-center gap-3 pt-1 text-xs">
                    <Link
                      to={`/devices/${encodeURIComponent(inc.role_id)}`}
                      className="font-mono text-sky-400 hover:underline"
                    >
                      device: {inc.role_id}
                    </Link>
                    {inc.root_cause_role_id && inc.root_cause_role_id !== inc.role_id && (
                      <Link
                        to={`/devices/${encodeURIComponent(inc.root_cause_role_id)}`}
                        className="font-mono text-amber-300 hover:underline"
                      >
                        root cause: {inc.root_cause_role_id}
                      </Link>
                    )}

                    {inc.has_raw_snapshot && (
                      <>
                        <button
                          type="button"
                          onClick={() => void toggleSnapshot(inc.incident_id)}
                          className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200 hover:border-sky-500/60 cursor-pointer"
                        >
                          {isOpen ? (
                            <ChevronDown className="h-3 w-3" />
                          ) : (
                            <ChevronRight className="h-3 w-3" />
                          )}
                          <FileCode className="h-3 w-3 text-sky-400" />
                          Redacted Snapshot
                        </button>
                        <button
                          type="button"
                          onClick={() => void downloadFixture(inc.incident_id)}
                          className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200 hover:border-emerald-500/60 cursor-pointer"
                        >
                          <Download className="h-3 w-3 text-emerald-400" />
                          Export Test Fixture
                        </button>
                      </>
                    )}
                  </div>

                  {isOpen && (
                    <div className="mt-2 rounded-lg border border-slate-800 bg-slate-950 p-3 text-[11px] font-mono text-slate-300 overflow-x-auto">
                      {snap === 'loading' && <span className="text-slate-500">Decompressing zstd snapshot…</span>}
                      {snap === 'error' && <span className="text-rose-400">Failed to load snapshot.</span>}
                      {snap && snap !== 'loading' && snap !== 'error' && (
                        <pre className="whitespace-pre-wrap break-all">
                          {JSON.stringify(snap, null, 2)}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
