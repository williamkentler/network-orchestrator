import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, BatteryWarning, KeyRound, ShieldCheck } from 'lucide-react';
import { useDeviceDetail, useTelemetry } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';
import { TelemetryChart } from '../components/TelemetryChart';
import { formatRelativeTime, formatUptime } from '../lib/format';

function MetricPanel({ roleId, metric, hours }: { roleId: string; metric: string; hours: number }) {
  const { data } = useTelemetry(roleId, metric, hours);
  return (
    <TelemetryChart
      metric={metric}
      points={data?.points ?? []}
      resolution={data?.resolution ?? 'raw'}
    />
  );
}

export function DeviceDetailPage() {
  const { roleId = '' } = useParams();
  const [hours, setHours] = useState(24);
  const { data, isLoading, error } = useDeviceDetail(roleId, 168);

  if (isLoading) {
    return <div className="py-16 text-center text-sm text-slate-500">Loading device inspector…</div>;
  }
  if (error || !data) {
    return (
      <div className="space-y-4">
        <Link to="/devices" className="inline-flex items-center gap-1 text-xs text-sky-400 hover:underline">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to Devices
        </Link>
        <EmptyState title="Device not found" description={error instanceof Error ? error.message : roleId} />
      </div>
    );
  }

  const { device, observation: obs, capabilities, active_issues, recent_incidents, available_metrics } = data;
  const capEntries = Object.entries(capabilities?.capabilities ?? {});

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Link
            to="/devices"
            className="inline-flex items-center gap-1 text-xs text-slate-400 hover:text-sky-400 mb-2"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> All Devices
          </Link>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-xl font-bold text-slate-100">{device.identity.display_name}</h1>
            <Badge value={obs?.status ?? 'unknown'} />
            <Badge value={obs?.assurance ?? 'inferred'} />
          </div>
          <p className="mt-1 text-xs text-slate-400 font-mono">
            {device.identity.role_id} · {device.role} · {device.domain} · {device.location}
          </p>
        </div>

        <div className="flex items-center gap-2">
          {device.ups_protected ? (
            <Badge tone="ok">
              <ShieldCheck className="h-3.5 w-3.5" /> UPS Protected
            </Badge>
          ) : (
            <Badge tone="warn">
              <BatteryWarning className="h-3.5 w-3.5" /> Unprotected Mains
            </Badge>
          )}
          {device.credentials_configured && (
            <Badge tone="info">
              <KeyRound className="h-3.5 w-3.5" /> Credentials Configured
            </Badge>
          )}
        </div>
      </div>

      {/* Hardware & Runtime Summary */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <Card title="Hardware & Driver" className="lg:col-span-2">
          <dl className="grid grid-cols-2 sm:grid-cols-3 gap-4 text-xs">
            <div>
              <dt className="text-slate-500">Management IP</dt>
              <dd className="mt-0.5 font-mono text-slate-200">{device.management_ip ?? '—'}</dd>
            </div>
            <div>
              <dt className="text-slate-500">MAC Address</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {device.identity.hardware?.mac_address ?? '—'}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Hardware Model</dt>
              <dd className="mt-0.5 text-slate-200">
                {device.identity.hardware?.model ?? '—'}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Driver Plugin</dt>
              <dd className="mt-0.5 font-mono text-sky-300">{device.driver_name}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Managed By</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {device.managed_by ? (
                  <Link
                    to={`/devices/${encodeURIComponent(device.managed_by)}`}
                    className="text-sky-400 hover:underline"
                  >
                    {device.managed_by}
                  </Link>
                ) : (
                  'Standalone'
                )}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Uptime</dt>
              <dd className="mt-0.5 text-slate-200">{formatUptime(obs?.uptime_seconds)}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Firmware</dt>
              <dd className="mt-0.5 text-slate-200">
                {obs?.system?.firmware_version ?? device.identity.hardware?.firmware_version ?? '—'}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Latency</dt>
              <dd className="mt-0.5 text-slate-200">
                {obs?.latency_ms != null ? `${obs.latency_ms} ms` : '—'}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Last Observed</dt>
              <dd className="mt-0.5 text-slate-200">{formatRelativeTime(obs?.observed_at)}</dd>
            </div>
          </dl>

          {device.notes && (
            <p className="mt-4 border-t border-slate-800 pt-3 text-xs text-slate-400 leading-relaxed">
              {device.notes}
            </p>
          )}
        </Card>

        <Card title="Topology Blast Radius">
          <div className="space-y-4 text-xs">
            <div>
              <div className="text-slate-400 font-medium mb-1.5">
                Upstream Dependencies ({device.upstream_role_ids?.length ?? 0})
              </div>
              {device.upstream_role_ids?.length ? (
                <div className="flex flex-wrap gap-1.5">
                  {device.upstream_role_ids.map((rid) => (
                    <Link
                      key={rid}
                      to={`/devices/${encodeURIComponent(rid)}`}
                      className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[11px] text-sky-300 hover:border-sky-500"
                    >
                      {rid}
                    </Link>
                  ))}
                </div>
              ) : (
                <span className="text-slate-500">Root / no upstream links modeled.</span>
              )}
            </div>

            <div>
              <div className="text-slate-400 font-medium mb-1.5">
                Downstream Impact ({device.downstream_role_ids?.length ?? 0})
              </div>
              {device.downstream_role_ids?.length ? (
                <div className="flex flex-wrap gap-1.5">
                  {device.downstream_role_ids.map((rid) => (
                    <Link
                      key={rid}
                      to={`/devices/${encodeURIComponent(rid)}`}
                      className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[11px] text-amber-300 hover:border-amber-500"
                    >
                      {rid}
                    </Link>
                  ))}
                </div>
              ) : (
                <span className="text-slate-500">Leaf device — 0 downstream nodes depend on it.</span>
              )}
            </div>
          </div>
        </Card>
      </div>

      {/* Telemetry Time-Series */}
      <Card
        title="Live Telemetry History"
        subtitle="Reads merged RAM ring buffer + SQLite history without forcing SD-card writes"
        action={
          <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
            {[
              { label: '6h', val: 6 },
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
        }
      >
        {available_metrics?.length ? (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {available_metrics.map((metric) => (
              <MetricPanel key={metric} roleId={device.identity.role_id} metric={metric} hours={hours} />
            ))}
          </div>
        ) : (
          <EmptyState
            title="No numeric telemetry series recorded yet"
            description="Passive or unprobed devices do not emit numeric samples unless linked to a probe or controller."
          />
        )}
      </Card>

      {/* Capabilities + Redacted Driver Config + Incidents */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <Card title="Probed Capabilities">
          {capEntries.length === 0 ? (
            <EmptyState title="No capabilities declared or probed" />
          ) : (
            <div className="divide-y divide-slate-800/70 text-xs">
              {capEntries.map(([key, sup]) => (
                <div key={key} className="py-2.5 first:pt-0 last:pb-0 flex items-start justify-between gap-2">
                  <div>
                    <code className="text-slate-200">{key}</code>
                    {sup.note && <p className="mt-0.5 text-slate-400">{sup.note}</p>}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <Badge value={sup.level} />
                    <Badge value={sup.assurance} />
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card title={`Recent Incidents (${recent_incidents?.length ?? 0})`}>
          {active_issues && active_issues.length > 0 && (
            <div className="mb-3 space-y-2">
              {active_issues.map((iss) => (
                <div
                  key={iss.issue_id}
                  className="rounded-lg border border-amber-700/60 bg-amber-950/40 p-2.5 text-xs"
                >
                  <div className="font-semibold text-amber-200">{iss.title}</div>
                  <div className="text-amber-300/80 mt-0.5">{iss.summary}</div>
                </div>
              ))}
            </div>
          )}
          {!recent_incidents?.length ? (
            <EmptyState title="No incidents recorded for this device in the last 7 days" />
          ) : (
            <div className="divide-y divide-slate-800/70 text-xs">
              {recent_incidents.map((inc) => (
                <div key={inc.incident_id} className="py-2.5 first:pt-0 last:pb-0">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <Badge value={inc.severity} />
                      <span className="font-semibold text-slate-200">{inc.title}</span>
                    </div>
                    <span className="text-slate-500">{formatRelativeTime(inc.ts)}</span>
                  </div>
                  <p className="mt-1 text-slate-400">{inc.plain_english_summary}</p>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
