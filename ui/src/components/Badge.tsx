import type { ReactNode } from 'react';

type Tone = 'ok' | 'warn' | 'err' | 'info' | 'neutral' | 'accent';

const TONE_MAP: Record<string, Tone> = {
  up: 'ok',
  ready: 'ok',
  healthy: 'ok',
  full: 'ok',
  verified: 'ok',
  platinum: 'accent',
  gold: 'ok',

  degraded: 'warn',
  attention_needed: 'warn',
  warning: 'warn',
  unmodeled: 'warn',
  partial: 'warn',
  read_only: 'warn',
  silver: 'info',

  down: 'err',
  blocked: 'err',
  critical: 'err',
  none: 'err',

  info: 'info',
  modeled: 'info',
  bronze: 'neutral',
  inferred: 'neutral',
  best_effort: 'neutral',
  unknown: 'neutral',
};

const TONE_CLASSES: Record<Tone, string> = {
  ok: 'bg-emerald-950/90 text-emerald-300 border-emerald-700/60',
  warn: 'bg-amber-950/90 text-amber-300 border-amber-700/60',
  err: 'bg-rose-950/90 text-rose-300 border-rose-700/60',
  info: 'bg-sky-950/90 text-sky-300 border-sky-700/60',
  accent: 'bg-indigo-950/90 text-indigo-300 border-indigo-700/60',
  neutral: 'bg-slate-800/90 text-slate-300 border-slate-700',
};

export function Badge({
  value,
  tone,
  children,
  className = '',
}: {
  value?: string;
  tone?: Tone;
  children?: ReactNode;
  className?: string;
}) {
  const resolvedTone = tone ?? (value ? TONE_MAP[value.toLowerCase()] : undefined) ?? 'neutral';
  const label = children ?? (value ? value.replace(/_/g, ' ') : '');
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide whitespace-nowrap ${TONE_CLASSES[resolvedTone]} ${className}`}
    >
      {label}
    </span>
  );
}
