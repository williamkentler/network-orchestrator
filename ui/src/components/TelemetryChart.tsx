import { useState } from 'react';
import { formatMetricLabel, formatMetricValue, formatTimestamp } from '../lib/format';

export interface TelemetryPointItem {
  ts: number;
  value: number;
  min?: number | null;
  max?: number | null;
}

export function TelemetryChart({
  metric,
  points,
  resolution,
  height = 150,
}: {
  metric: string;
  points: TelemetryPointItem[];
  resolution: string;
  height?: number;
}) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  if (!points.length) {
    return (
      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-4 text-xs text-slate-500">
        No {formatMetricLabel(metric)} samples recorded in this window yet.
      </div>
    );
  }

  const vals = points.map((p) => p.value);
  const minVal = Math.min(...vals);
  const maxVal = Math.max(...vals);
  const avgVal = vals.reduce((a, b) => a + b, 0) / vals.length;
  const latest = points[points.length - 1];

  const padX = 10;
  const padY = 14;
  const width = 560;
  const spanY = maxVal - minVal || 1;
  const minTs = points[0].ts;
  const maxTs = points[points.length - 1].ts;
  const spanTs = maxTs - minTs || 1;

  const coords = points.map((p, i) => {
    const x =
      points.length === 1
        ? width / 2
        : padX + ((p.ts - minTs) / spanTs) * (width - padX * 2);
    const y =
      points.length === 1 || maxVal === minVal
        ? height / 2
        : padY + (1 - (p.value - minVal) / spanY) * (height - padY * 2);
    return { x, y, p, i };
  });

  const linePath = coords.map((c, idx) => `${idx === 0 ? 'M' : 'L'} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ');
  const areaPath =
    coords.length > 1
      ? `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${(height - padY).toFixed(1)} L ${coords[0].x.toFixed(1)} ${(height - padY).toFixed(1)} Z`
      : '';

  const hovered = hoverIdx !== null ? coords[hoverIdx] : null;

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div>
          <span className="text-xs font-semibold text-slate-200">{formatMetricLabel(metric)}</span>
          <span className="ml-2 text-[11px] text-slate-500">
            {points.length} pts · {resolution}
          </span>
        </div>
        <div className="flex items-center gap-3 text-xs">
          <span className="text-slate-400">
            Min <strong className="text-slate-200">{formatMetricValue(metric, minVal)}</strong>
          </span>
          <span className="text-slate-400">
            Avg <strong className="text-slate-200">{formatMetricValue(metric, avgVal)}</strong>
          </span>
          <span className="text-slate-400">
            Max <strong className="text-slate-200">{formatMetricValue(metric, maxVal)}</strong>
          </span>
          <span className="text-sky-400 font-semibold">
            {hovered
              ? `${formatMetricValue(metric, hovered.p.value)} (${formatTimestamp(hovered.p.ts)})`
              : `Now ${formatMetricValue(metric, latest.value)}`}
          </span>
        </div>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-36 overflow-visible select-none"
        onMouseLeave={() => setHoverIdx(null)}
        onMouseMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          const relX = ((e.clientX - rect.left) / rect.width) * width;
          let best = 0;
          let bestDist = Infinity;
          coords.forEach((c, idx) => {
            const d = Math.abs(c.x - relX);
            if (d < bestDist) {
              bestDist = d;
              best = idx;
            }
          });
          setHoverIdx(best);
        }}
      >
        <defs>
          <linearGradient id={`grad-${metric}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#38bdf8" stopOpacity="0.28" />
            <stop offset="100%" stopColor="#38bdf8" stopOpacity="0.0" />
          </linearGradient>
        </defs>

        <line
          x1={padX}
          y1={height - padY}
          x2={width - padX}
          y2={height - padY}
          stroke="#1e293b"
          strokeWidth="1"
        />
        <line
          x1={padX}
          y1={padY}
          x2={width - padX}
          y2={padY}
          stroke="#1e293b"
          strokeDasharray="3 3"
          strokeWidth="1"
        />

        {areaPath && <path d={areaPath} fill={`url(#grad-${metric})`} />}
        <path d={linePath} fill="none" stroke="#38bdf8" strokeWidth="2" strokeLinejoin="round" />

        {hovered && (
          <>
            <line
              x1={hovered.x}
              y1={padY}
              x2={hovered.x}
              y2={height - padY}
              stroke="#475569"
              strokeDasharray="3 3"
              strokeWidth="1"
            />
            <circle cx={hovered.x} cy={hovered.y} r="4" fill="#38bdf8" stroke="#0f172a" strokeWidth="2" />
          </>
        )}
      </svg>

      <div className="mt-1 flex justify-between text-[10px] text-slate-500">
        <span>{formatTimestamp(minTs)}</span>
        <span>{formatTimestamp(maxTs)}</span>
      </div>
    </div>
  );
}
