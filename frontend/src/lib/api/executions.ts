import type { ExecutionEventItem } from '@/types/api';
import type { AuthenticatedRequest } from '@/lib/api/messages';

export interface ExecutionEventListParams {
  executionId: number;
  afterSequence?: number;
  limit?: number;
}

/** The recorded, ordered progress events of one execution (owner only). */
export async function listExecutionEvents(request: AuthenticatedRequest, params: ExecutionEventListParams, signal?: AbortSignal): Promise<ExecutionEventItem[]> {
  const searchParams = new URLSearchParams({ after_sequence: String(params.afterSequence ?? 0), limit: String(params.limit ?? 200) });

  return request<ExecutionEventItem[]>(`/api/v1/executions/${params.executionId}/events?${searchParams.toString()}`, {
    method: 'GET',
    signal,
  });
}
