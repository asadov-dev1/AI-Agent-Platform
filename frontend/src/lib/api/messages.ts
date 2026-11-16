import type { MessageItem } from '@/types/api';

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

export interface MessageListParams {
  conversationId: number;
  afterId?: number;
  limit?: number;
}

export async function listMessages(request: AuthenticatedRequest, params: MessageListParams, signal?: AbortSignal): Promise<MessageItem[]> {
  const searchParams = new URLSearchParams({ after_id: String(params.afterId ?? 0), limit: String(params.limit ?? 50) });

  return request<MessageItem[]>(`/api/v1/conversations/${params.conversationId}/messages?${searchParams.toString()}`, {
    method: 'GET',
    signal,
  });
}

export async function sendMessage(request: AuthenticatedRequest, params: {
  conversationId: number;
  content: string;
  preferredModel?: string | null;
  preferredAgentId?: string | null;
  fileIds?: number[];
}): Promise<MessageItem> {
  return request<MessageItem>(`/api/v1/conversations/${params.conversationId}/messages`, {
    method: 'POST',
    json: {
      content: params.content,
      preferred_model: params.preferredModel ?? null,
      preferred_agent_id: params.preferredAgentId ?? null,
      file_ids: params.fileIds ?? [],
    },
  });
}
