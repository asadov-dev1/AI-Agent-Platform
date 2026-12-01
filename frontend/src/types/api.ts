export type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export interface ConversationItem {
  id: number;
  title: string | null;
  project_id: number | null;
  created_at: string;
}

export interface MessageItem {
  id: number;
  conversation_id: number;
  role: string;
  content: string;
  status: string;
  selected_agent_id: string | null;
  selected_model: string | null;
  created_at: string;
  error?: string | null;
}

export interface MetricsSummary {
  since_hours: number;
  total_count: number;
  completed_count: number;
  failed_count: number;
  success_rate: number | null;
  avg_latency_ms: number | null;
  avg_retry_count: number | null;
  by_model: Record<string, number>;
  by_agent: Record<string, number>;
}

export interface ApiErrorShape {
  detail?: string;
  message?: string;
  error?: string;
}

export interface AuthTokens {
  accessToken: string;
  refreshToken: string;
  tokenType: string;
}

export interface ModelCatalogEntry {
  model_id: string;
  display_name: string;
  provider?: 'openrouter' | 'groq' | string;
  input_per_token_usd?: string | null;
  output_per_token_usd?: string | null;
}

export interface AgentCatalogEntry {
  agent_id: string;
  display_name: string;
  description: string;
  capabilities: string[];
}

export interface ExecutionEventItem {
  execution_id: number;
  event_type: string;
  sequence: number;
  payload: Record<string, unknown>;
  created_at: string;
}

export type WorkspaceRole = 'owner' | 'admin' | 'member';
export type ProjectRole = 'owner' | 'admin' | 'member' | 'viewer';

export interface WorkspaceItem {
  id: number;
  name: string;
  description: string | null;
  owner_id: number;
  created_at: string;
  updated_at: string;
  member_role?: WorkspaceRole;
}

export interface WorkspaceMemberItem {
  user_id: number;
  username: string;
  role: WorkspaceRole;
  created_at: string;
}

export interface ProjectItem {
  id: number;
  workspace_id: number;
  name: string;
  description: string | null;
  /** Standing project context given to every agent in this project's chats. */
  instructions?: string | null;
  /** Used when a message names no agent / model; null = automatic. */
  default_agent_id?: string | null;
  default_model?: string | null;
  owner_id: number;
  created_at: string;
  updated_at: string;
  member_role?: ProjectRole;
}

export interface ProjectMemberItem {
  user_id: number;
  username: string;
  role: ProjectRole;
  created_at: string;
}

export type SandboxRuntime = 'python' | 'node';
export type SandboxStatus = 'queued' | 'starting' | 'running' | 'completed' | 'failed' | 'timed_out' | 'terminated';

export interface SandboxItem {
  id: number;
  project_id: number;
  user_id: number;
  conversation_id: number | null;
  status: SandboxStatus;
  runtime: SandboxRuntime;
  command: string;
  files: Record<string, string>;
  environment: Record<string, string>;
  stdout: string | null;
  stderr: string | null;
  exit_code: number | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
  cpu_limit: number | null;
  memory_limit_mb: number | null;
  timeout_seconds: number;
  max_output_bytes: number;
}

export interface SandboxEventItem {
  sandbox_id: number;
  sequence: number;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
}