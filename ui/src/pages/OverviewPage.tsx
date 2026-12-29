import { useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Gauge,
  Radar,
  Server,
  ShieldAlert,
  Users,
} from 'lucide-react';
import { useBottlenecks, useClients, useDiscovery, useSummary, useTwin } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState, KpiCard } from '../components/Card';
import { formatRelativeTime } from '../lib/format';

export function OverviewPage() {
  const [hours, setHours] = useState(168);
  const { data: summary, isLoading } = useSummary(hours);
  const { data: twin } = useTwin();
  const { data: bottlenecks } = useBottlenecks();
  const { data: clients } = useClients();
  const { data: discovery } = useDiscovery();

  const blockedFindings = (bottlenecks ?? []).filter((b) => b.status !== 'ready');
  const activeIssues = twin?.active_issues ?? [];

  return (
    <div className="space-y-6">
      {/* Header + Window Picker */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-100">
            {summary?.site_name ?? twin?.site.name ?? 'Site Overview'}
          </h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Since Last Visit command center · observe health, bottlenecks, and anomalies at a glance.
          </p>
        </div>
        <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-1 text-xs">
          {[
            { label: '24h', val: 24 },
            { label: '7d', val: 168 },
            { label: '30d', val: 720 },
          ].map((opt) => (
            <button
              key={opt.val}
              type="button"
              onClick={() => setHours(opt.val)}
              className={`rounded-md px-3 py-1 font-medium cursor-pointer transition-colors ${
                hours === opt.val
                  ? 'bg-sky-500/20 text-sky-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      {/* Health Banner */}
      <div
        className={`rounded-xl border px-5 py-4 flex flex-wrap items-center justify-between gap-3 ${
          summary?.overall_health === 'healthy'
            ? 'border-emerald-800/70 bg-emerald-950/30'
            : summary?.overall_health === 'degraded'
              ? 'border-rose-800/70 bg-rose-950/30'
              : 'border-amber-800/70 bg-amber-950/25'
        }`}
      >
        <div className="flex items-start gap-3">
          {summary?.overall_health === 'healthy' ? (
            <CheckCircle2 className="h-5 w-5 text-emerald-400 mt-0.5 shrink-0" />
          ) : (
            <AlertTriangle
              className={`h-5 w-5 mt-0.5 shrink-0 ${
                summary?.overall_health === 'degraded' ? 'text-rose-400' : 'text-amber-400'
              }`}
            />
          )}
          <div>
            <div className="flex items-center gap-2">
              <Badge value={summary?.overall_health ?? 'unknown'} />
              <span className="text-xs text-slate-400">Last {hours}h digest</span>
            </div>
            <p className="mt-1 text-sm font-medium text-slate-100">
              {isLoading ? 'Loading site digest…' : summary?.headline}
            </p>
          </div>
        </div>
        <Link
          to="/topology"
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900/80 px-3 py-1.5 text-xs font-semibold text-sky-300 hover:bg-slate-800"
        >
          Open Network Map <ArrowRight className="h-3.5 w-3.5" />
        </Link>
      </div>

      {/* KPI Strip */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-3.5">
        <KpiCard
          label="Devices Up"
          value={
            <span>
              {summary?.devices_up ?? 0}
              <span className="text-sm font-normal text-slate-500">
                {' '}
                / {summary?.devices_total ?? twin?.devices.length ?? 0}
              </span>
            </span>
          }
          hint={
            summary?.devices_down
              ? `${summary.devices_down} offline`
              : `${summary?.devices_unknown ?? 0} passive / unprobed`
          }
          tone={summary?.devices_down ? 'err' : 'ok'}
          icon={<Server className="h-4 w-4" />}
        />
        <KpiCard
          label="Active Clients"
          value={clients?.length ?? 0}
          hint={`${(clients ?? []).filter((c) => c.wireless).length} Wi-Fi · ${(clients ?? []).filter((c) => !c.wireless).length} wired`}
          tone="accent"
          icon={<Users className="h-4 w-4" />}
        />
        <KpiCard
          label="Unmodeled LAN"
          value={discovery?.unmodeled_count ?? 0}
          hint={`${discovery?.total ?? 0} total MACs discovered`}
          tone={(discovery?.unmodeled_count ?? 0) > 0 ? 'warn' : 'ok'}
          icon={<Radar className="h-4 w-4" />}
        />
        <KpiCard
          label="Blocked Goals"
          value={summary?.blocked_goals_count ?? 0}
          hint={`${summary?.degraded_goals_count ?? 0} degraded capability goals`}
          tone={(summary?.blocked_goals_count ?? 0) > 0 ? 'warn' : 'ok'}
          icon={<Gauge className="h-4 w-4" />}
        />
        <KpiCard
          label={`Incidents (${hours}h)`}
          value={summary?.incidents_count ?? 0}
          hint={`${summary?.uptime_resets_count ?? 0} reboots · ${summary?.power_events_count ?? 0} power`}
          tone={(summary?.incidents_count ?? 0) > 0 ? 'warn' : 'ok'}
          icon={<AlertTriangle className="h-4 w-4" />}
        />
      </div>

      {/* Active Plugin Issues (HA Repairs style) */}
      {activeIssues.length > 0 && (
        <Card
          title={
            <span className="inline-flex items-center gap-2 text-amber-300">
              <ShieldAlert className="h-4 w-4" /> Active Plugin & Health Issues ({activeIssues.length})
            </span>
          }
        >
          <div className="divide-y divide-slate-800">
            {activeIssues.map((iss) => (
              <div key={iss.issue_id} className="py-3 first:pt-0 last:pb-0 flex flex-wrap justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <Badge value={iss.severity} />
                    <span className="text-sm font-semibold text-slate-100">{iss.title}</span>
                    <code className="text-xs text-slate-400">{iss.role_id}</code>
                  </div>
                  <p className="mt-1 text-xs text-slate-300">{iss.summary}</p>
                  {iss.remediation && (
                    <p className="mt-1 text-xs text-sky-300">Next step: {iss.remediation}</p>
                  )}
                </div>
                <span className="text-xs text-slate-500">
                  Last seen {formatRelativeTime(iss.last_seen_at)}
                </span>
              </div>
            ))}
          </div>
        </Card>
      )}

      {/* Two-Column Detail Grid */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        <Card
          title="Top Hardware & Topology Bottlenecks"
          subtitle="What currently limits site-wide capabilities and what upgrades unlock"
          action={
            <Link to="/bottlenecks" className="text-xs font-medium text-sky-400 hover:text-sky-300">
              View all ({bottlenecks?.length ?? 0}) →
            </Link>
          }
        >
          {blockedFindings.length === 0 ? (
            <EmptyState
              title="All modeled site goals are ready"
              description="No hardware or link bottlenecks detected."
            />
          ) : (
            <div className="space-y-4">
              {blockedFindings.slice(0, 4).map((b) => (
                <div
                  key={b.goal_id}
                  className="rounded-lg border border-slate-800 bg-slate-950/60 p-3.5 space-y-1.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Badge value={b.status} />
                      <span className="text-sm font-semibold text-slate-100">{b.goal_title}</span>
                    </div>
                    <Badge value={b.assurance} />
                  </div>
                  <p className="text-xs text-slate-300 leading-relaxed">{b.plain_english_reason}</p>
                  {b.what_if_upgrade && (
                    <div className="pt-1 text-xs text-sky-300">
                      <span className="font-semibold">What-If:</span> {b.what_if_upgrade.action}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card
          title={`Recent Incidents (${hours}h)`}
          subtitle="Flight-recorder outages, unexpected reboots, and driver fault captures"
          action={
            <Link to="/incidents" className="text-xs font-medium text-sky-400 hover:text-sky-300">
              Full timeline →
            </Link>
          }
        >
          {!summary?.recent_incidents?.length ? (
            <EmptyState
              title="Quiet window — zero incidents recorded"
              description="State transitions, uptime resets, power events, and driver errors appear here automatically."
            />
          ) : (
            <div className="divide-y divide-slate-800/80">
              {summary.recent_incidents.slice(0, 6).map((inc) => (
                <div key={inc.incident_id} className="py-3 first:pt-0 last:pb-0">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Badge value={inc.severity} />
                      <span className="text-sm font-medium text-slate-100">{inc.title}</span>
                    </div>
                    <span className="text-xs text-slate-500">{formatRelativeTime(inc.ts)}</span>
                  </div>
                  <p className="mt-1 text-xs text-slate-400">{inc.plain_english_summary}</p>
                  <div className="mt-1.5 flex items-center gap-2 text-[11px] text-slate-500">
                    <Link
                      to={`/devices/${encodeURIComponent(inc.role_id)}`}
                      className="text-sky-400 hover:underline font-mono"
                    >
                      {inc.role_id}
                    </Link>
                    {inc.has_raw_snapshot && <Badge tone="accent">Fault Snapshot</Badge>}
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
