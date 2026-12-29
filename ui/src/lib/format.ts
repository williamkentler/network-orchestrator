export function formatUptime(seconds: number | null | undefined): string {
  if (seconds == null || Number.isNaN(seconds)) return '—';
  const s = Math.max(0, Math.floor(seconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return 'never';
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return iso;
  const diffSec = Math.round((Date.now() - t) / 1000);
  if (diffSec < 0) {
    const abs = Math.abs(diffSec);
    if (abs < 60) return `in ${abs}s`;
    if (abs < 3600) return `in ${Math.round(abs / 60)}m`;
    return `in ${Math.round(abs / 3600)}h`;
  }
  if (diffSec < 5) return 'just now';
  if (diffSec < 60) return `${diffSec}s ago`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return `${Math.floor(diffSec / 86400)}d ago`;
}

export function formatTimestamp(isoOrUnix: string | number | null | undefined): string {
  if (isoOrUnix == null) return '—';
  const d = typeof isoOrUnix === 'number' ? new Date(isoOrUnix * 1000) : new Date(isoOrUnix);
  if (Number.isNaN(d.getTime())) return String(isoOrUnix);
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatMetricLabel(metric: string): string {
  const labels: Record<string, string> = {
    latency_ms: 'Latency (ms)',
    packet_loss_pct: 'Packet Loss (%)',
    uptime_seconds: 'Uptime (s)',
    client_count: 'Active Clients',
    poe_watts: 'PoE Draw (W)',
    ups_battery_pct: 'UPS Battery (%)',
    ups_load_pct: 'UPS Load (%)',
    ups_input_voltage: 'UPS Input Voltage (V)',
    cpu_util: 'CPU Utilization (%)',
    mem_util: 'Memory Utilization (%)',
    link_speed_mbps: 'Link Speed (Mbps)',
  };
  return labels[metric] ?? metric.replace(/_/g, ' ');
}

export function formatMetricValue(metric: string, value: number): string {
  if (metric === 'latency_ms') return `${value.toFixed(1)} ms`;
  if (metric.endsWith('_pct') || metric.endsWith('_util')) return `${value.toFixed(0)}%`;
  if (metric === 'link_speed_mbps') return `${value.toFixed(0)} Mbps`;
  if (metric === 'poe_watts') return `${value.toFixed(1)} W`;
  if (metric === 'ups_input_voltage') return `${value.toFixed(1)} V`;
  if (metric === 'uptime_seconds') return formatUptime(value);
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}
