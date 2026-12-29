import type { ReactNode } from 'react';

export function Card({
  title,
  subtitle,
  action,
  children,
  className = '',
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section
      className={`rounded-xl border border-slate-800 bg-slate-900/80 shadow-sm ${className}`}
    >
      {(title || action) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-5 py-3.5">
          <div>
            {title && <h2 className="text-sm font-semibold text-slate-100">{title}</h2>}
            {subtitle && <p className="mt-0.5 text-xs text-slate-400">{subtitle}</p>}
          </div>
          {action && <div className="flex items-center gap-2">{action}</div>}
        </div>
      )}
      <div className="p-5">{children}</div>
    </section>
  );
}

export function KpiCard({
  label,
  value,
  hint,
  icon,
  tone = 'neutral',
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  icon?: ReactNode;
  tone?: 'neutral' | 'ok' | 'warn' | 'err' | 'accent';
}) {
  const ring: Record<string, string> = {
    neutral: 'border-slate-800',
    ok: 'border-emerald-800/60',
    warn: 'border-amber-700/60',
    err: 'border-rose-700/60',
    accent: 'border-sky-800/60',
  };
  return (
    <div
      className={`rounded-xl border ${ring[tone]} bg-slate-900/80 px-4 py-3.5 flex items-start justify-between gap-3`}
    >
      <div className="min-w-0">
        <div className="text-xs font-medium text-slate-400">{label}</div>
        <div className="mt-1 text-2xl font-bold tracking-tight text-slate-100">{value}</div>
        {hint && <div className="mt-1 text-xs text-slate-400 truncate">{hint}</div>}
      </div>
      {icon && <div className="rounded-lg bg-slate-800/80 p-2 text-slate-300 shrink-0">{icon}</div>}
    </div>
  );
}

export function EmptyState({ title, description }: { title: string; description?: string }) {
  return (
    <div className="rounded-lg border border-dashed border-slate-800 py-10 px-6 text-center">
      <div className="text-sm font-medium text-slate-300">{title}</div>
      {description && <p className="mt-1 text-xs text-slate-500">{description}</p>}
    </div>
  );
}
