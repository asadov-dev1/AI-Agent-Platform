import type { SandboxItem, SandboxEventItem } from '@/types/api';

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

export async function createSandbox(
  request: AuthenticatedRequest,
  payload: {
    runtime: 'python' | 'node';
    command: string;
    files?: Record<string, string>;
    environment?: Record<string, string>;
    conversationId?: number | null;
    cpuLimit?: number | null;
    memoryLimitMb?: number | null;
    timeoutSeconds?: number;
    maxOutputBytes?: number;
  },
  projectId: number
): Promise<SandboxItem> {
  return request(`/api/v1/sandbox?project_id=${projectId}`, {
    method: 'POST',
    json: payload,
  });
}

export async function listSandboxes(
  request: AuthenticatedRequest,
  params?: { projectId?: number | null; beforeId?: number | null; limit?: number }
): Promise<SandboxItem[]> {
  const searchParams = new URLSearchParams();

  if (params?.projectId !== undefined && params.projectId !== null) {
    searchParams.set('project_id', String(params.projectId));
  }

  if (params?.beforeId !== undefined && params.beforeId !== null) {
    searchParams.set('before_id', String(params.beforeId));
  }

  if (params?.limit !== undefined) {
    searchParams.set('limit', String(params.limit));
  }

  const query = searchParams.toString();
  const path = query ? `/api/v1/sandbox?${query}` : '/api/v1/sandbox';

  return request<SandboxItem[]>(path, {
    method: 'GET',
  });
}

export async function getSandbox(
  request: AuthenticatedRequest,
  sandboxId: number
): Promise<SandboxItem> {
  return request(`/api/v1/sandbox/${sandboxId}`, {
    method: 'GET',
  });
}

export async function getSandboxEvents(
  request: AuthenticatedRequest,
  sandboxId: number,
  params?: { afterSequence?: number; limit?: number }
): Promise<SandboxEventItem[]> {
  const searchParams = new URLSearchParams();

  if (params?.afterSequence !== undefined) {
    searchParams.set('after_sequence', String(params.afterSequence));
  }

  if (params?.limit !== undefined) {
    searchParams.set('limit', String(params.limit));
  }

  const query = searchParams.toString();
  const path = query ? `/api/v1/sandbox/${sandboxId}/events?${query}` : `/api/v1/sandbox/${sandboxId}/events`;

  return request<SandboxEventItem[]>(path, {
    method: 'GET',
  });
}

export async function terminateSandbox(
  request: AuthenticatedRequest,
  sandboxId: number
): Promise<SandboxItem> {
  return request(`/api/v1/sandbox/${sandboxId}/terminate`, {
    method: 'POST',
  });
}