import type { ConversationItem } from '@/types/api';

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

export async function listConversations(request: AuthenticatedRequest, params?: { beforeId?: number | null; limit?: number; projectId?: number | null }): Promise<ConversationItem[]> {
  const searchParams = new URLSearchParams();

  if (params?.beforeId !== undefined && params.beforeId !== null) {
    searchParams.set('before_id', String(params.beforeId));
  }

  if (params?.limit !== undefined) {
    searchParams.set('limit', String(params.limit));
  }

  if (params?.projectId !== undefined && params.projectId !== null) {
    searchParams.set('project_id', String(params.projectId));
  }

  const query = searchParams.toString();
  const path = query ? `/api/v1/conversations?${query}` : '/api/v1/conversations';

  return request<ConversationItem[]>(path, {
    method: 'GET',
  });
}

export async function createConversation(request: AuthenticatedRequest, payload: { title?: string | null; projectId?: number | null }): Promise<ConversationItem> {
  const searchParams = new URLSearchParams();
  if (payload.projectId !== undefined && payload.projectId !== null) {
    searchParams.set('project_id', String(payload.projectId));
  }
  const query = searchParams.toString();
  const path = query ? `/api/v1/conversations?${query}` : '/api/v1/conversations';

  return request<ConversationItem>(path, {
    method: 'POST',
    json: { title: payload.title },
  });
}
export async function renameConversation(request: AuthenticatedRequest, conversationId: number, title: string | null): Promise<ConversationItem> {
  return request<ConversationItem>(`/api/v1/conversations/${conversationId}`, {
    method: 'PATCH',
    json: { title },
  });
}

export async function deleteConversation(request: AuthenticatedRequest, conversationId: number): Promise<void> {
  await request<unknown>(`/api/v1/conversations/${conversationId}`, { method: 'DELETE' });
}

export async function getConversation(request: AuthenticatedRequest, conversationId: number): Promise<ConversationItem> {
  return request<ConversationItem>(`/api/v1/conversations/${conversationId}`, { method: 'GET' });
}
