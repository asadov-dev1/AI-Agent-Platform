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
}

export type RunStatus = "queued" | "running" | "completed" | "failed" | "cancelled" | "planned" | "paused";

export interface WorkflowRun {
  id: number;
  status: RunStatus;
  workflow_id: number | null;
  goal: string | null;
}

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
}

export interface GoalCreate {
  title: string;
  description?: string;
  run_prompt?: string;
  importance?: number;
  deadline_at?: string;
  interval_minutes?: number;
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
}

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
