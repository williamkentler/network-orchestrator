import { useState } from 'react';
import { CalendarClock, Lock, ShieldAlert, Zap } from 'lucide-react';
import { useHealth, useSetBurst, useTwin } from '../api/hooks';
import { Badge } from '../components/Badge';
import { Card, EmptyState } from '../components/Card';
import { formatRelativeTime } from '../lib/format';

export function SettingsPage() {
  const { data: twin } = useTwin();
  const { data: health } = useHealth();
  const burstMut = useSetBurst();
  const [burstDuration, setBurstDuration] = useState(900);

  const burstActive = twin?.burst_mode ?? health?.burst_mode ?? false;
  const protectedWindows = twin?.site?.protected_windows ?? [];
  const activeIssues = twin?.active_issues ?? [];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-slate-100">Operations &amp; Configuration</h1>
        <p className="mt-0.5 text-sm text-slate-400">
          Site metadata, protected live-event windows, burst diagnostic controls, and change-safety posture.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <Card title="Site & Runtime Status">
          <dl className="grid grid-cols-2 gap-3.5 text-xs">
            <div>
              <dt className="text-slate-500">Site Name</dt>
              <dd className="mt-0.5 text-slate-200 font-medium">{twin?.site.name ?? '—'}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Site ID</dt>
              <dd className="mt-0.5 font-mono text-slate-200">{health?.site_id ?? '—'}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Timezone</dt>
              <dd className="mt-0.5 text-slate-200">{twin?.site.timezone ?? 'UTC'}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Orchestrator Host Role</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {twin?.site.orchestrator_host_role_id ?? '—'}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Version / Commit</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {health?.version ?? '—'} ({health?.git_sha ?? '…'})
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Twin Revision</dt>
              <dd className="mt-0.5 font-mono text-slate-200">rev {twin?.revision ?? 0}</dd>
            </div>
          </dl>
        </Card>

        <Card
          title="Burst Diagnostics Mode"
          subtitle="Temporarily accelerate polling to 2s during active troubleshooting (respects plugin opt-outs)"
        >
          <div className="space-y-3.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-slate-400">Current State</span>
              <Badge tone={burstActive ? 'warn' : 'neutral'}>
                {burstActive ? `Active (${formatRelativeTime(twin?.burst_until)})` : 'Normal Polling'}
              </Badge>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                value={burstDuration}
                onChange={(e) => setBurstDuration(Number(e.target.value))}
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200"
              >
                <option value={300}>5 minutes</option>
                <option value={900}>15 minutes</option>
                <option value={1800}>30 minutes</option>
                <option value={3600}>60 minutes</option>
              </select>

              <button
                type="button"
                onClick={() =>
                  burstMut.mutate(
                    burstActive
                      ? { enabled: false }
                      : { enabled: true, durationSeconds: burstDuration },
                  )
                }
                disabled={burstMut.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-3.5 py-1.5 font-semibold text-sky-300 hover:bg-sky-500/25 cursor-pointer"
              >
                <Zap className="h-3.5 w-3.5" />
                {burstActive ? 'Disable Burst Mode' : 'Enable Burst Mode'}
              </button>
            </div>
          </div>
        </Card>
      </div>

      <Card
        title={
          <span className="inline-flex items-center gap-2">
            <CalendarClock className="h-4 w-4 text-sky-400" /> Protected Maintenance Windows
          </span>
        }
        subtitle="Recurring live-event windows where disruptive changes are automatically blocked"
      >
        {protectedWindows.length === 0 ? (
          <EmptyState title="No protected windows defined in site.yaml" />
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
            {protectedWindows.map((w) => (
              <div
                key={w.name}
                className="rounded-lg border border-slate-800 bg-slate-950/60 p-3.5 space-y-1.5"
              >
                <div className="font-semibold text-slate-100">{w.name}</div>
                <div className="text-slate-300">
                  {w.days.join(', ')} · {w.start_local}–{w.end_local}
                </div>
                {w.protected_tags && w.protected_tags.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-1">
                    {w.protected_tags.map((t) => (
                      <Badge key={t} tone="warn">
                        {t}
                      </Badge>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card
        title={
          <span className="inline-flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-amber-400" /> Active Plugin Issues ({activeIssues.length})
          </span>
        }
      >
        {activeIssues.length === 0 ? (
          <EmptyState title="All plugins healthy — zero active issues" />
        ) : (
          <div className="divide-y divide-slate-800 text-xs">
            {activeIssues.map((iss) => (
              <div key={iss.issue_id} className="py-3 first:pt-0 last:pb-0 space-y-1">
                <div className="flex items-center gap-2">
                  <Badge value={iss.severity} />
                  <span className="font-semibold text-slate-100">{iss.title}</span>
                  <code className="text-slate-400">
                    {iss.role_id} ({iss.plugin_id})
                  </code>
                </div>
                <p className="text-slate-300">{iss.summary}</p>
                {iss.remediation && <p className="text-sky-300">Remediation: {iss.remediation}</p>}
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card
        title={
          <span className="inline-flex items-center gap-2">
            <Lock className="h-4 w-4 text-indigo-400" /> Scoped Network Changes (Read-Only Shadow Mode)
          </span>
        }
        subtitle="v0.2+ Plan / Diff / Human-Approved Apply pipeline"
      >
        <p className="text-xs text-slate-400 leading-relaxed">
          This instance is running in strict <strong className="text-slate-200">Read-Only Shadow Mode</strong>.
          Once OpenWrt / DD-WRT plugins and the scoped <code className="text-sky-300">IntentPlanner</code> /{' '}
          <code className="text-sky-300">IntentApplier</code> workflow are enabled, cross-provider SSID, VLAN,
          and DHCP change plans will appear here for human diff review, protected-window verification, and
          automatic rollback verification before anything touches live hardware.
        </p>
      </Card>
    </div>
  );
}
