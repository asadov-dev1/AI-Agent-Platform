export interface Me {
  user_id: number;
  username: string;
  key_id: number;
  key_prefix: string;
  name: string;
  scopes: string[];
  rate_limit_per_minute: number;
  expires_at: string | null;
  api_version: string;
}

export interface Conversation {
  id: number;
  title: string | null;
  project_id: number | null;
  created_at: string;
}

export type MessageStatus = "pending" | "completed" | "failed";

export interface Message {
  id: number;
  role: string;
  content: string;
  status: MessageStatus;
  selected_agent_id: string | null;
  selected_model: string | null;
  created_at: string;
}

export interface Execution {
  id: number;
  message_id: number;
  conversation_id: number;
  status: string;
  selected_agent_id: string | null;
  selected_model: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface ExecutionEvent {
  execution_id: number;
  sequence: number;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface Agent {
  agent_id: string;
  display_name: string;
  description: string;
  capabilities: string[];
  source: string;
}

export interface Workflow {
  id: number;
  name: string;
  description: string;
  definition: Record<string, unknown>;
  is_enabled: boolean;
  project_id: number | null;
  schedule_interval_minutes: number | null;
  next_run_at: string | null;
  owner_id: number;
  schedule_input: string | null;
  is_template: boolean;
  trigger_event: string | null;
  chain_source_id: number | null;
  chain_on: string | null;
  has_webhook: boolean;
  created_at: string;
  updated_at: string;
}

export type RunStatus = "queued" | "running" | "completed" | "failed" | "cancelled" | "planned" | "paused";

export interface WorkflowRun {
  id: number;
  status: RunStatus;
  workflow_id: number | null;
  goal: string | null;
  project_id: number | null;
  budget: Record<string, unknown> | null;
  deadline_at: string | null;
  decisions: unknown[];
  config: Record<string, unknown> | null;
  attempt: number;
  pause_requested: boolean;
  definition: Record<string, unknown> | null;
  trigger: string;
  input: string;
  step_results: unknown[];
  /** The run's final result once `status` is "completed". */
  output: string | null;
  error: string | null;
  total_tokens: number;
  /** Decimal string, as the API returns it. */
  cost_usd: string;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  /** Completed, but at least one step failed and the run carried on. */
  partial: boolean;
}

/** Limits for an autonomous goal run; every field is optional (server defaults apply). */
export interface GoalBudget {
  max_tokens?: number | null;
  max_duration_seconds?: number | null;
  max_revisions?: number | null;
  max_cost_usd?: number | null;
}

export type Milestone = { title: string; done: boolean };

export interface Goal {
  id: number;
  title: string;
  description: string;
  run_prompt: string | null;
  importance: number;
  status: string;
  progress: number;
  interval_minutes: number | null;
  deadline_at: string | null;
  next_run_at: string | null;
  run_count: number;
  created_at: string;
  milestones: Milestone[];
  last_run_at: string | null;
  last_run_id: number | null;
  updated_at: string;
}

export interface GoalCreate {
  title: string;
  description?: string;
  run_prompt?: string;
  importance?: number;
  deadline_at?: string;
  interval_minutes?: number;
  milestones?: { title: string; done?: boolean }[];
}

export interface PlatformFile {
  id: number;
  project_id: number;
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  status: string;
  error: string | null;
  has_text: boolean;
  created_at: string;
  user_id: number;
  processed_at: string | null;
  chunk_count: number;
  embedded_chunks: number;
}

export type FileText = { id: number; filename: string; status: string; text: string; truncated: boolean };

export type ModelCatalogEntry = {
  model_id: string;
  display_name: string;
  provider: string;
  tiers: string[];
  is_default: boolean;
  input_per_token_usd: string | null;
  output_per_token_usd: string | null;
  fallbacks: string[];
};

export type ToolCatalogEntry = { tool_id: string; description: string; risk_level: string; requires_approval: boolean };

export type UsageSummary = { total_messages: number; total_tokens: number; total_cost_usd: string };

export type Quota = {
  monthly_token_limit: number;
  monthly_tokens_used: number;
  monthly_cost_limit_usd: string;
  monthly_cost_used_usd: string;
  daily_message_limit: number;
  daily_messages_used: number;
  month_started_at: string;
  day_started_at: string;
  has_override: boolean;
  exceeded: string | null;
};

/** One Server-Sent Event; `id` is the resume cursor. */
export interface StreamEvent<T = Record<string, unknown>> {
  event: string;
  data: T;
  id: string | null;
}

export interface SendOptions {
  model?: string;
  agentId?: string;
  fileIds?: number[];
  /** 16-64 chars of A-Za-z0-9_-; a retried send with the same key returns the original reply. */
  idempotencyKey?: string;
}

// --- tool operations (interactive login: ManagementClient) ---------------------------------
// One recorded side-effecting tool call. "uncertain": the platform cannot tell
// whether it took effect; it is never repeated automatically until it is
// reconciled or resolved by its owner.

export type ToolOperationStatus = "pending" | "executing" | "completed" | "failed" | "uncertain";
/** verified: the platform checked the external system. owner_confirmed: the owner asserted it. */
export type ResolutionKind = "verified" | "owner_confirmed";
export type ResolveOutcome = "confirmed_applied" | "confirmed_not_applied" | "unresolved";

export interface ToolOperationDecision {
  id: number;
  actor: "owner" | "reconciliation";
  outcome: "applied" | "not_applied" | "unresolved";
  /** True only when the platform established the outcome itself. */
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
