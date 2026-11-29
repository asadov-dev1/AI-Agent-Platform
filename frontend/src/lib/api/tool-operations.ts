import type { AuthenticatedRequest } from '@/lib/api/platform';
import type { ResolveOutcome, ToolOperation, ToolOperationDetail, ToolOperationStatus } from '@/types/tool-operations';

type Req = AuthenticatedRequest;
const BASE = '/api/v1/tool-operations';

/** A fresh key per user decision: a retried request (double click, network
 * retry) is answered with the first result instead of a conflict. */
export function newDecisionKey(): string {
  const random = typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
  return `op-${random}`.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 64);
}

export const listToolOperations = (r: Req, status?: ToolOperationStatus) =>
  r<ToolOperation[]>(`${BASE}?limit=50${status ? `&status=${status}` : ''}`, { method: 'GET' });
export const getToolOperation = (r: Req, id: number) => r<ToolOperationDetail>(`${BASE}/${id}`, { method: 'GET' });
export const resolveToolOperation = (r: Req, id: number, outcome: ResolveOutcome, key: string, note?: string) =>
  r<ToolOperationDetail>(`${BASE}/${id}/resolve`, {
    method: 'POST', json: note ? { outcome, note } : { outcome }, headers: { 'Idempotency-Key': key },
  });
export const reconcileToolOperation = (r: Req, id: number, key: string) =>
  r<ToolOperationDetail>(`${BASE}/${id}/reconcile`, { method: 'POST', headers: { 'Idempotency-Key': key } });
