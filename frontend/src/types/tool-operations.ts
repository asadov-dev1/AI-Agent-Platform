/** A recorded side-effecting tool call (GET /api/v1/tool-operations). */
export type ToolOperationStatus = 'pending' | 'executing' | 'completed' | 'failed' | 'uncertain';
/** verified: the platform checked the external system. owner_confirmed: the owner asserted it. */
export type ResolutionKind = 'verified' | 'owner_confirmed';
export type ResolveOutcome = 'confirmed_applied' | 'confirmed_not_applied' | 'unresolved';

export interface ToolOperationDecision {
  id: number;
  actor: 'owner' | 'reconciliation';
  outcome: 'applied' | 'not_applied' | 'unresolved';
  verified: boolean;
  episode: number;
  evidence: Record<string, unknown>;
  note: string | null;
  created_at: string;
}

export interface ToolOperation {
  id: number;
  workflow_run_id: number | null;
  execution_id: number | null;
  step_key: string;
  tool_id: string;
  status: ToolOperationStatus;
  side_effect: string;
  provider_idempotent: boolean;
  tries: number;
  summary: Record<string, unknown>;
  error: string | null;
  resolution: string | null;
  resolution_kind: ResolutionKind | null;
  has_result: boolean;
  reconcilable: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  uncertain_at: string | null;
}

export interface ToolOperationDetail extends ToolOperation {
  reference: Record<string, unknown> | null;
  decisions: ToolOperationDecision[];
}
