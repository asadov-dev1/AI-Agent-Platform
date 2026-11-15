import type { ModelCatalogEntry, AgentCatalogEntry } from '@/types/api';

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

export async function getModels(request: AuthenticatedRequest): Promise<ModelCatalogEntry[]> {
  return request<ModelCatalogEntry[]>('/api/v1/models', {
    method: 'GET',
  });
}

export async function getAgents(request: AuthenticatedRequest): Promise<AgentCatalogEntry[]> {
  return request<AgentCatalogEntry[]>('/api/v1/agents', {
    method: 'GET',
  });
}