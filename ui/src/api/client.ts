import type { components } from './schema';

export type HealthResponse = components['schemas']['HealthResponse'];
export type SinceLastVisitSummary = components['schemas']['SinceLastVisitSummary'];
export type TwinSnapshotResponse = components['schemas']['TwinSnapshotResponse'];
export type TwinDeviceView = components['schemas']['TwinDeviceView'];
export type DeviceDetailResponse = components['schemas']['DeviceDetailResponse'];
export type DeviceObservation = components['schemas']['DeviceObservation'];
export type CapabilityProfile = components['schemas']['CapabilityProfile'];
export type BottleneckFinding = components['schemas']['BottleneckFinding'];
export type ObservedClient = components['schemas']['ObservedClient'];
export type DiscoveryResponse = components['schemas']['DiscoveryResponse'];
export type DiscoveredDevice = components['schemas']['DiscoveredDevice'];
export type IncidentEvent = components['schemas']['IncidentEvent'];
export type FaultSnapshot = components['schemas']['FaultSnapshot'];
export type FixtureExportResponse = components['schemas']['FixtureExportResponse'];
export type PluginDescriptor = components['schemas']['PluginDescriptor'];
export type PluginIssue = components['schemas']['PluginIssue'];
export type TelemetrySeriesResponse = components['schemas']['TelemetrySeriesResponse'];
export type BurstStatusResponse = components['schemas']['BurstStatusResponse'];
export type LinkSpec = components['schemas']['LinkSpec'];
export type Layer3TopologyResponse = components['schemas']['Layer3TopologyResponse'];
export type Layer3NetworkView = components['schemas']['Layer3NetworkView'];
export type Layer3MemberNode = components['schemas']['Layer3MemberNode'];
export type Layer3ClientSummary = components['schemas']['Layer3ClientSummary'];
export type Layer3SsidView = components['schemas']['Layer3SsidView'];
export type Layer3RouteEdge = components['schemas']['Layer3RouteEdge'];

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: {
      Accept: 'application/json',
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
      ...init?.headers,
    },
    ...init,
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // ignore non-json error body
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export const api = {
  health: () => fetchJson<HealthResponse>('/healthz'),
  summary: (hours = 168) => fetchJson<SinceLastVisitSummary>(`/api/v1/summary?hours=${hours}`),
  twin: () => fetchJson<TwinSnapshotResponse>('/api/v1/twin'),
  layer3Topology: () => fetchJson<Layer3TopologyResponse>('/api/v1/topology/layer3'),
  deviceDetail: (roleId: string, hours = 168) =>
    fetchJson<DeviceDetailResponse>(
      `/api/v1/devices/${encodeURIComponent(roleId)}?hours=${hours}`,
    ),
  telemetry: (roleId: string, metric: string, hours = 24, resolution: 'auto' | 'raw' | '5m' = 'auto') =>
    fetchJson<TelemetrySeriesResponse>(
      `/api/v1/telemetry?role_id=${encodeURIComponent(roleId)}&metric=${encodeURIComponent(metric)}&hours=${hours}&resolution=${resolution}`,
    ),
  bottlenecks: () => fetchJson<BottleneckFinding[]>('/api/v1/bottlenecks'),
  clients: () => fetchJson<ObservedClient[]>('/api/v1/clients'),
  plugins: () => fetchJson<PluginDescriptor[]>('/api/v1/plugins'),
  issues: () => fetchJson<PluginIssue[]>('/api/v1/issues'),
  discovery: () => fetchJson<DiscoveryResponse>('/api/v1/discovery'),
  runDiscoveryScan: () => fetchJson<DiscoveryResponse>('/api/v1/discovery/scan', { method: 'POST' }),
  incidents: (params: { hours?: number; limit?: number; roleId?: string; category?: string } = {}) => {
    const q = new URLSearchParams();
    q.set('hours', String(params.hours ?? 168));
    q.set('limit', String(params.limit ?? 100));
    if (params.roleId) q.set('role_id', params.roleId);
    if (params.category) q.set('category', params.category);
    return fetchJson<IncidentEvent[]>(`/api/v1/incidents?${q.toString()}`);
  },
  incidentSnapshot: (incidentId: string) =>
    fetchJson<FaultSnapshot>(`/api/v1/incidents/${encodeURIComponent(incidentId)}/snapshot`),
  exportFixture: (incidentId: string) =>
    fetchJson<FixtureExportResponse>(
      `/api/v1/diagnostics/export-fixture/${encodeURIComponent(incidentId)}`,
    ),
  setBurst: (enabled: boolean, durationSeconds?: number) =>
    fetchJson<BurstStatusResponse>('/api/v1/diagnostics/burst', {
      method: 'PUT',
      body: JSON.stringify({
        enabled,
        ...(durationSeconds != null ? { duration_seconds: durationSeconds } : {}),
      }),
    }),
};
