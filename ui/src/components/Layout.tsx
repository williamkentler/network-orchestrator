import { useState } from 'react';
import { NavLink, Outlet } from 'react-router-dom';
import {
  Activity,
  AlertTriangle,
  Cpu,
  Gauge,
  LayoutDashboard,
  Menu,
  Network,
  Plug,
  Radar,
  RefreshCw,
  Server,
  Settings,
  ShieldAlert,
  Users,
  X,
  Zap,
} from 'lucide-react';
import { useHealth, useRunDiscoveryScan, useSetBurst, useTwin } from '../api/hooks';
import { formatRelativeTime } from '../lib/format';
import { Badge } from './Badge';

interface NavItem {
  to: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  end?: boolean;
}

const NAV_GROUPS: { title: string; items: NavItem[] }[] = [
  {
    title: 'Observe',
    items: [
      { to: '/', label: 'Overview', icon: LayoutDashboard, end: true },
      { to: '/topology', label: 'Network Map', icon: Network },
      { to: '/devices', label: 'Devices', icon: Server },
      { to: '/clients', label: 'Clients', icon: Users },
    ],
  },
  {
    title: 'Diagnose',
    items: [
      { to: '/discovery', label: 'LAN Discovery', icon: Radar },
      { to: '/bottlenecks', label: 'Bottlenecks', icon: Gauge },
      { to: '/incidents', label: 'Incidents', icon: AlertTriangle },
    ],
  },
  {
    title: 'System',
    items: [
      { to: '/plugins', label: 'Plugins & Drivers', icon: Plug },
      { to: '/settings', label: 'Operations & Config', icon: Settings },
    ],
  },
];

export function Layout() {
  const [mobileOpen, setMobileOpen] = useState(false);
  const { data: twin } = useTwin();
  const { data: health } = useHealth();
  const burstMut = useSetBurst();
  const scanMut = useRunDiscoveryScan();

  const burstActive = twin?.burst_mode ?? health?.burst_mode ?? false;
  const activeIssuesCount = twin?.active_issues?.length ?? 0;
  const siteName = twin?.site?.name ?? 'network-orchestrator';

  const sidebarContent = (
    <div className="flex h-full flex-col bg-slate-950 border-r border-slate-800/90">
      <div className="flex items-center justify-between gap-2 px-4 py-4 border-b border-slate-800/80">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 border border-sky-500/30 text-sky-400 shrink-0">
            <Cpu className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <div className="text-sm font-bold text-slate-100 truncate">NetOrch</div>
            <div className="text-[11px] text-slate-400 truncate">{siteName}</div>
          </div>
        </div>
        <button
          type="button"
          className="lg:hidden rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
          onClick={() => setMobileOpen(false)}
          aria-label="Close navigation"
        >
          <X className="h-5 w-5" />
        </button>
      </div>

      <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-5">
        {NAV_GROUPS.map((group) => (
          <div key={group.title}>
            <div className="px-2.5 mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              {group.title}
            </div>
            <div className="space-y-0.5">
              {group.items.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.end}
                    onClick={() => setMobileOpen(false)}
                    className={({ isActive }) =>
                      `flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm font-medium transition-colors ${
                        isActive
                          ? 'bg-sky-500/15 text-sky-300 border border-sky-500/30'
                          : 'text-slate-400 hover:bg-slate-900 hover:text-slate-100 border border-transparent'
                      }`
                    }
                  >
                    <Icon className="h-4 w-4 shrink-0" />
                    <span className="truncate">{item.label}</span>
                  </NavLink>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      <div className="border-t border-slate-800/80 px-4 py-3 text-[11px] text-slate-500 space-y-1">
        <div className="flex items-center justify-between">
          <span>Version</span>
          <code className="text-slate-300">
            {health?.version ?? '—'} ({health?.git_sha ?? '…'})
          </code>
        </div>
        <div className="flex items-center justify-between">
          <span>Mode</span>
          <Badge tone={health?.read_only === false ? 'warn' : 'info'}>
            {health?.read_only === false ? 'Apply Enabled' : 'Read-Only Shadow'}
          </Badge>
        </div>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex">
      {/* Desktop sidebar */}
      <aside className="hidden lg:block lg:w-60 lg:shrink-0 lg:sticky lg:top-0 lg:h-screen">
        {sidebarContent}
      </aside>

      {/* Mobile drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <div className="w-64 max-w-[80vw] h-full">{sidebarContent}</div>
          <div
            className="flex-1 bg-black/60 backdrop-blur-xs"
            onClick={() => setMobileOpen(false)}
          />
        </div>
      )}

      {/* Main content area */}
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="sticky top-0 z-30 border-b border-slate-800/90 bg-slate-950/90 backdrop-blur px-4 lg:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              className="lg:hidden rounded-lg border border-slate-800 bg-slate-900 p-1.5 text-slate-300 hover:bg-slate-800"
              aria-label="Open navigation"
            >
              <Menu className="h-5 w-5" />
            </button>
            <div className="flex items-center gap-2 text-xs text-slate-400">
              <Activity className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
              <span className="truncate">
                {twin?.last_poll_at
                  ? `Polled ${formatRelativeTime(twin.last_poll_at)} · rev ${twin.revision} · every ${twin.poll_interval_seconds}s`
                  : 'Waiting for initial poll…'}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            {activeIssuesCount > 0 && (
              <NavLink
                to="/settings"
                className="inline-flex items-center gap-1.5 rounded-lg border border-amber-700/60 bg-amber-950/60 px-2.5 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-900/60"
              >
                <ShieldAlert className="h-3.5 w-3.5" />
                {activeIssuesCount} active issue{activeIssuesCount === 1 ? '' : 's'}
              </NavLink>
            )}

            <button
              type="button"
              onClick={() => scanMut.mutate()}
              disabled={scanMut.isPending || twin?.discovery_in_progress}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50 cursor-pointer"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${scanMut.isPending || twin?.discovery_in_progress ? 'animate-spin' : ''}`}
              />
              {scanMut.isPending || twin?.discovery_in_progress ? 'Scanning LAN…' : 'Scan LAN'}
            </button>

            <button
              type="button"
              onClick={() => burstMut.mutate({ enabled: !burstActive })}
              disabled={burstMut.isPending}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors cursor-pointer ${
                burstActive
                  ? 'border-amber-500/70 bg-amber-500/20 text-amber-200 hover:bg-amber-500/30'
                  : 'border-sky-500/40 bg-sky-500/15 text-sky-300 hover:bg-sky-500/25'
              }`}
            >
              <Zap className="h-3.5 w-3.5" />
              {burstActive
                ? `Burst ON (${formatRelativeTime(twin?.burst_until)})`
                : 'Burst Diagnostics'}
            </button>
          </div>
        </header>

        <main className="flex-1 p-4 lg:p-6 max-w-[1440px] w-full mx-auto">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
