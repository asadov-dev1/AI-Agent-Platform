import type { MetricsSummary } from '@/types/api';

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

export async function getMetricsSummary(request: AuthenticatedRequest, sinceHours = 24): Promise<MetricsSummary> {
  return request<MetricsSummary>(`/api/v1/metrics/summary?since_hours=${sinceHours}`, {
    method: 'GET',
  });
}
