import { useState } from 'react';
import { ChevronDown, ChevronRight, Code2 } from 'lucide-react';
import { usePlugins } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';

export function PluginsPage() {
  const { data: plugins, isLoading } = usePlugins();
  const [openSchema, setOpenSchema] = useState<string | null>(null);

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold text-slate-100">Plugins &amp; Drivers</h1>
        <p className="mt-0.5 text-sm text-slate-400">
          Composable plugins auto-discovered via Python entry points — ready for OpenWrt, DD-WRT, and third-party modules.
        </p>
      </div>

      {isLoading ? (
        <div className="py-12 text-center text-sm text-slate-500">Loading plugin registry…</div>
      ) : !plugins?.length ? (
        <EmptyState title="No plugins loaded" />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {plugins.map((p) => {
            const schemaOpen = openSchema === p.plugin_id;
            return (
              <Card
                key={p.plugin_id}
                title={
                  <span className="inline-flex items-center gap-2">
                    <span>{p.display_name}</span>
                    <code className="text-xs font-normal text-slate-400">{p.plugin_id}</code>
                  </span>
                }
                subtitle={p.description || 'No description provided'}
                action={
                  <div className="flex items-center gap-1.5">
                    <Badge value={p.quality_tier} />
                    <Badge tone="neutral">API v{p.api_version}</Badge>
                  </div>
                }
              >
                <div className="space-y-3.5 text-xs">
                  <div className="flex flex-wrap gap-1.5">
                    {(p.traits ?? []).map((t) => (
                      <Badge key={t} tone="info">
                        {t}
                      </Badge>
                    ))}
                    {p.is_experimental && <Badge tone="warn">Experimental</Badge>}
                    {p.supports_atomic_rollback && <Badge tone="ok">Atomic Rollback</Badge>}
                  </div>

                  <dl className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                    <div>
                      <dt className="text-slate-500">Scope</dt>
                      <dd className="text-slate-200 font-medium">
                        {(p.management_scope ?? 'passive_twin').replace(/_/g, ' ')}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">Transport</dt>
                      <dd className="text-slate-200 font-medium">
                        {(p.transport_class ?? 'passive').replace(/_/g, ' ')}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">Burst Mode</dt>
                      <dd className="text-slate-200 font-medium">
                        {p.supports_burst_mode ? 'Supported' : 'Opt-out (Protected)'}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">Poll Interval</dt>
                      <dd className="text-slate-200">
                        {p.default_poll_interval_seconds}s (min {p.min_poll_interval_seconds}s)
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">Timeout / Concurrency</dt>
                      <dd className="text-slate-200">
                        {p.default_timeout_seconds}s · max {p.max_concurrency}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">Source</dt>
                      <dd className="text-slate-200">{p.source} v{p.version}</dd>
                    </div>
                  </dl>

                  {p.config_schema && (
                    <div>
                      <button
                        type="button"
                        onClick={() => setOpenSchema(schemaOpen ? null : p.plugin_id)}
                        className="inline-flex items-center gap-1.5 text-sky-400 hover:text-sky-300 font-medium cursor-pointer"
                      >
                        {schemaOpen ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        <Code2 className="h-3.5 w-3.5" />
                        Config JSON Schema
                      </button>
                      {schemaOpen && (
                        <pre className="mt-2 rounded-lg border border-slate-800 bg-slate-950 p-3 text-[11px] font-mono text-slate-300 overflow-x-auto max-h-64">
                          {JSON.stringify(p.config_schema, null, 2)}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
