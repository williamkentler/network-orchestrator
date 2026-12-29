import { Link } from 'react-router-dom';
import { Sparkles, Wrench } from 'lucide-react';
import { useBottlenecks } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';

export function BottlenecksPage() {
  const { data: findings, isLoading } = useBottlenecks();

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold text-slate-100">Hardware Capabilities &amp; Bottlenecks</h1>
        <p className="mt-0.5 text-sm text-slate-400">
          Surfaces exactly which hardware or physical link limits each site goal, and what upgrades unlock.
        </p>
      </div>

      {isLoading ? (
        <div className="py-12 text-center text-sm text-slate-500">Evaluating site goals…</div>
      ) : !findings?.length ? (
        <EmptyState title="No site capability goals defined in site.yaml" />
      ) : (
        <div className="grid grid-cols-1 gap-4">
          {findings.map((b) => (
            <Card
              key={b.goal_id}
              title={
                <span className="inline-flex items-center gap-2.5">
                  <Badge value={b.status} />
                  <span>{b.goal_title}</span>
                </span>
              }
              subtitle={`Goal ID: ${b.goal_id}`}
              action={<Badge value={b.assurance}>Assurance: {b.assurance}</Badge>}
            >
              <div className="space-y-4 text-xs">
                <p className="text-sm text-slate-200 leading-relaxed">{b.plain_english_reason}</p>

                <div className="flex flex-wrap gap-6">
                  {b.limiting_devices && b.limiting_devices.length > 0 && (
                    <div>
                      <div className="text-slate-400 font-semibold mb-1.5">Limiting Device(s)</div>
                      <div className="flex flex-wrap gap-1.5">
                        {b.limiting_devices.map((rid) => (
                          <Link
                            key={rid}
                            to={`/devices/${encodeURIComponent(rid)}`}
                            className="rounded-md border border-rose-800/60 bg-rose-950/40 px-2 py-0.5 font-mono text-rose-300 hover:border-rose-500"
                          >
                            {rid}
                          </Link>
                        ))}
                      </div>
                    </div>
                  )}

                  {b.affected_downstream && b.affected_downstream.length > 0 && (
                    <div>
                      <div className="text-slate-400 font-semibold mb-1.5">
                        Affected Downstream ({b.affected_downstream.length})
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {b.affected_downstream.map((rid) => (
                          <Link
                            key={rid}
                            to={`/devices/${encodeURIComponent(rid)}`}
                            className="rounded-md border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-slate-300 hover:border-sky-500 hover:text-sky-300"
                          >
                            {rid}
                          </Link>
                        ))}
                      </div>
                    </div>
                  )}
                </div>

                {b.manual_workaround && (
                  <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 flex items-start gap-2.5">
                    <Wrench className="h-4 w-4 text-slate-400 mt-0.5 shrink-0" />
                    <div>
                      <div className="font-semibold text-slate-300">Current Workaround</div>
                      <p className="mt-0.5 text-slate-400">{b.manual_workaround}</p>
                    </div>
                  </div>
                )}

                {b.what_if_upgrade && (
                  <div className="rounded-lg border border-sky-800/60 bg-sky-950/25 p-3.5 flex items-start gap-2.5">
                    <Sparkles className="h-4 w-4 text-sky-400 mt-0.5 shrink-0" />
                    <div>
                      <div className="font-semibold text-sky-300">
                        What-If Upgrade: {b.what_if_upgrade.action}
                      </div>
                      {b.what_if_upgrade.unlocks && b.what_if_upgrade.unlocks.length > 0 && (
                        <ul className="mt-1.5 list-disc list-inside space-y-0.5 text-slate-300">
                          {b.what_if_upgrade.unlocks.map((u) => (
                            <li key={u}>{u}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>
                )}
              </div>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
