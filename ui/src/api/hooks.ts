import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from './client';

export function useHealth() {
  return useQuery({
    queryKey: ['health'],
    queryFn: api.health,
    refetchInterval: 15_000,
  });
}

export function useTwin() {
  return useQuery({
    queryKey: ['twin'],
    queryFn: api.twin,
    refetchInterval: (query) => {
      const burst = query.state.data?.burst_mode;
      return burst ? 3_000 : 15_000;
    },
  });
}

export function useLayer3Topology() {
  return useQuery({
    queryKey: ['layer3-topology'],
    queryFn: api.layer3Topology,
    refetchInterval: 15_000,
  });
}

export function useSummary(hours = 168) {
  return useQuery({
    queryKey: ['summary', hours],
    queryFn: () => api.summary(hours),
    refetchInterval: 20_000,
  });
}

export function useDeviceDetail(roleId: string, hours = 168) {
  return useQuery({
    queryKey: ['device-detail', roleId, hours],
    queryFn: () => api.deviceDetail(roleId, hours),
    enabled: Boolean(roleId),
    refetchInterval: 15_000,
  });
}

export function useTelemetry(
  roleId: string,
  metric: string,
  hours = 24,
  resolution: 'auto' | 'raw' | '5m' = 'auto',
) {
  return useQuery({
    queryKey: ['telemetry', roleId, metric, hours, resolution],
    queryFn: () => api.telemetry(roleId, metric, hours, resolution),
    enabled: Boolean(roleId && metric),
    refetchInterval: 30_000,
  });
}

export function useBottlenecks() {
  return useQuery({
    queryKey: ['bottlenecks'],
    queryFn: api.bottlenecks,
    refetchInterval: 30_000,
  });
}

export function useClients() {
  return useQuery({
    queryKey: ['clients'],
    queryFn: api.clients,
    refetchInterval: 15_000,
  });
}

export function useDiscovery() {
  return useQuery({
    queryKey: ['discovery'],
    queryFn: api.discovery,
    refetchInterval: (query) => (query.state.data?.discovery_in_progress ? 2_000 : 30_000),
  });
}

export function useIncidents(params: {
  hours?: number;
  limit?: number;
  roleId?: string;
  category?: string;
}) {
  return useQuery({
    queryKey: ['incidents', params],
    queryFn: () => api.incidents(params),
    refetchInterval: 30_000,
  });
}

export function usePlugins() {
  return useQuery({
    queryKey: ['plugins'],
    queryFn: api.plugins,
    staleTime: 60_000,
  });
}

export function useSetBurst() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ enabled, durationSeconds }: { enabled: boolean; durationSeconds?: number }) =>
      api.setBurst(enabled, durationSeconds),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['twin'] });
      void qc.invalidateQueries({ queryKey: ['health'] });
    },
  });
}

export function useRunDiscoveryScan() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.runDiscoveryScan,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['discovery'] });
      void qc.invalidateQueries({ queryKey: ['twin'] });
    },
  });
}
