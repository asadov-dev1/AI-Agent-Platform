// Response shapes of the platform API (see the backend's app/schemas/*).

export interface Me {
  id: number;
  username: string;
  role: string;
  permissions: string[];
  created_at: string;
  must_change_password?: boolean;
}

export interface NotificationItem {
  id: number;
  kind: string;
  title: string;
  body: string;
  resource_type: string | null;
  resource_id: number | null;
  read_at: string | null;
  created_at: string;
}

export interface ApprovalItem {
  id: number;
  execution_id: number | null;
  workflow_run_id: number | null;
  tool_id: string;
  risk_level: string;
  arguments: Record<string, unknown>;
  status: 'pending' | 'approved' | 'rejected' | 'expired';
  reason: string | null;
  created_at: string;
  expires_at: string;
  decided_at: string | null;
}

export interface FileItem {
  id: number;
  project_id: number;
  user_id: number;
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  status: 'uploaded' | 'processing' | 'ready' | 'failed';
  error: string | null;
  has_text: boolean;
  created_at: string;
  processed_at: string | null;
  chunk_count: number;
  embedded_chunks: number;
}

export interface KnowledgeHit {
  file_id: number;
  filename: string;
  chunk_index: number;
  excerpt: string;
  match: 'semantic' | 'keyword' | 'both';
  score: number;
}

export interface KnowledgeSearchResult {
  query: string;
  results: KnowledgeHit[];
}

export interface ToolCatalogItem {
  tool_id: string;
  description: string;
  risk_level: string;
  requires_approval: boolean;
}

export interface CustomAgent {
  id: number;
  agent_ref: string;
  owner_id: number;
  name: string;
  description: string;
  system_prompt: string;
  allowed_tool_ids: string[];
  default_model: string | null;
  visibility: 'private' | 'public';
  review_status: 'none' | 'pending' | 'approved' | 'rejected';
  review_note: string | null;
  install_count: number;
  created_at: string;
  updated_at: string;
}

export interface MarketplaceAgent {
  id: number;
  agent_ref: string;
  name: string;
  description: string;
  allowed_tool_ids: string[];
  install_count: number;
  installed: boolean;
  is_own: boolean;
}

export interface WorkflowStepDef {
  id: string;
  name?: string;
  agent_id: string;
  prompt: string;
  depends_on: string[];
  model?: string | null;
  review?: { criteria: string; max_revisions: number } | null;
  when?: StepCondition | null;
  loop?: { until: StepCondition; max_iterations: number } | null;
  retries?: number;
  on_error?: 'fail' | 'continue';
  requires_approval?: boolean;
  position?: { x: number; y: number } | null;
}

export type ConditionOp = 'contains' | 'not_contains' | 'equals' | 'not_equals' | 'is_empty' | 'not_empty';
export interface StepCondition { source: string; op: ConditionOp; value: string }

export interface WorkflowTemplate {
  key: string;
  name: string;
  description: string;
  definition: { steps: WorkflowStepDef[] };
  builtin: boolean;
  workflow_id: number | null;
}

export interface WorkflowItem {
  id: number;
  owner_id: number;
  project_id: number | null;
  name: string;
  description: string;
  definition: { steps: WorkflowStepDef[] };
  is_enabled: boolean;
  schedule_interval_minutes: number | null;
  schedule_input: string | null;
  next_run_at: string | null;
  is_template: boolean;
  trigger_event: string | null;
  chain_source_id: number | null;
  chain_on: 'completed' | 'failed' | 'any' | null;
  has_webhook: boolean;
  created_at: string;
  updated_at: string;
}

export interface WorkflowStepResult {
  id: string;
  name: string;
  agent_id: string;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'skipped' | 'cancelled' | 'interrupted';
  skip_reason?: string;
  recoveries?: number;
  /** Side-effecting tool calls answered from the idempotency ledger. */
  replayed_operations?: number;
  /** Tool operations whose outcome is unknown (see /api/v1/tool-operations). */
  uncertain_operations?: number[];
  approval?: 'pending' | 'approved' | 'rejected';
  attempts?: number;
  iterations?: number;
  loop_exhausted?: boolean;
  continued?: boolean;
  output: string | null;
  error: string | null;
  tokens: number;
  latency_ms: number | null;
  revisions?: number;
  review?: {
    outcome: 'passed' | 'rejected' | 'skipped';
    rounds: number;
    feedback?: string;
    critic?: 'critic' | 'primary' | 'fallback';
    critic_model?: string;
    note?: string;
  };
  evidence?: Array<{ tool_id: string; succeeded: boolean; output: string }>;
}

export interface RunDecision {
  at: string;
  kind:
    | 'plan' | 'plan_failed' | 'plan_awaiting_approval' | 'plan_edited' | 'plan_approved' | 'plan_rejected'
    | 'delegation' | 'redelegation' | 'review' | 'merge' | 'budget_stop' | 'step_failed'
    | 'resume' | 'resumed' | 'paused' | 'retry' | 'memory_saved'
    | 'routing' | 'model_fallback' | 'context_compressed' | 'verification'
    | 'recovered' | 'checkpoint' | 'step_retry' | 'cancelled' | 'job_ended' | 'plan_invalid'
    | 'partial_completion' | 'step_awaiting_approval' | 'step_decided' | 'step_approved' | 'step_rejected'
    | 'operations_replayed' | 'operation_uncertain';
  step?: string;
  agent_id?: string;
  reason?: string;
  rationale?: string;
  outcome?: string;
  feedback?: string;
  tokens?: number;
  [key: string]: unknown;
}

export interface RunBudget {
  max_tokens: number;
  max_duration_seconds: number;
  max_revisions: number;
  max_cost_usd?: number;
}

export interface GoalRunOptions {
  budget?: Partial<RunBudget>;
  require_plan_approval?: boolean;
  critic_model?: string | null;
}

export type RunStatus = 'queued' | 'running' | 'planned' | 'paused' | 'completed' | 'failed' | 'cancelled';

export interface GoalRunConfig {
  require_plan_approval?: boolean;
  critic_model?: string | null;
  plan_approval_id?: number;
  seconds_left?: number | null;
  step_approvals?: Record<string, number>;
  awaiting_approval?: string[];
}

export interface WorkflowRun {
  id: number;
  workflow_id: number | null;
  goal: string | null;
  project_id: number | null;
  budget: RunBudget | null;
  deadline_at: string | null;
  decisions: RunDecision[];
  config: GoalRunConfig | null;
  attempt: number;
  pause_requested: boolean;
  definition: { steps: WorkflowStepDef[] } | null;
  status: RunStatus;
  trigger: string;
  input: string;
  step_results: WorkflowStepResult[];
  output: string | null;
  error: string | null;
  total_tokens: number;
  cost_usd: string;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  partial?: boolean;
}

export interface EvaluationCase {
  name: string;
  input: string;
  expected_contains: string[];
  forbidden_contains: string[];
  rubric: string | null;
}

export interface EvaluationSuite {
  id: number;
  name: string;
  description: string;
  cases: EvaluationCase[];
  created_at: string;
  updated_at: string;
}

export interface EvaluationCaseResult {
  name: string;
  score: number;
  passed: boolean;
  output: string | null;
  latency_ms: number | null;
  tokens: number;
  judge_score: number | null;
  judge_reason: string | null;
  error: string | null;
}

export interface EvaluationRun {
  id: number;
  suite_id: number;
  agent_id: string;
  model: string;
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  results: EvaluationCaseResult[];
  score: number | null;
  passed_cases: number;
  total_cases: number;
  total_tokens: number;
  cost_usd: string;
  avg_latency_ms: number | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface LeaderboardEntry {
  rank: number;
  agent_id: string;
  model: string;
  run_id: number;
  score: number;
  passed_cases: number;
  total_cases: number;
  avg_latency_ms: number | null;
  total_tokens: number;
  cost_usd: string;
  completed_at: string | null;
}

export interface AdminUser {
  id: number;
  username: string;
  role: 'user' | 'admin';
  is_active: boolean;
  created_at: string;
}

export interface QuotaStatus {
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
}

export interface AuditLogItem {
  id: number;
  actor_user_id: number | null;
  action: string;
  resource_type: string | null;
  resource_id: string | null;
  outcome: 'success' | 'failure' | 'denied';
  request_id: string | null;
  ip_address: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface SystemOverview {
  generated_at: string;
  users: { total: number; active: number; admins: number; new_last_24h: number };
  conversations: { total: number };
  executions: { by_status: Record<string, number>; last_24h: number };
  outbox: { by_status: Record<string, number>; oldest_pending_age_seconds: number | null };
  jobs: { by_status: Record<string, number> };
  workflow_runs: { by_status: Record<string, number> };
  files: { total: number; total_bytes: number };
  memories: { total: number };
  agents: { custom_total: number; pending_review: number };
  usage_last_24h: { total_tokens: number; total_cost_usd: string };
}

// --- Research Lab ------------------------------------------------------------------
export type ResearchDepth = 'quick' | 'standard' | 'deep';
export type ClaimStatus = 'verified' | 'single_source' | 'contradicted' | 'outdated' | 'unsupported';

export interface ResearchSummary {
  id: number;
  title: string;
  question: string;
  project_id: number | null;
  parent_id: number | null;
  run_id: number | null;
  depth: ResearchDepth;
  status: RunStatus | 'unknown';
  report_status: 'pending' | 'ready' | 'failed';
  source_count: number;
  total_tokens: number;
  cost_usd: string;
  created_at: string;
  updated_at: string;
  report_generated_at: string | null;
}

export interface ReportCitation { source_id: number; quote: string }
export interface ReportClaim {
  id: number;
  text: string;
  kind: 'fact' | 'estimate';
  status: ClaimStatus;
  time_sensitive: boolean;
  section: string;
  supporting: ReportCitation[];
  contradicting: ReportCitation[];
  independent_domains: number;
  note: string;
  challenge: string | null;
}
export interface ReportSource {
  id: number;
  title: string;
  url: string;
  domain: string;
  published_at: string | null;
  retrieved_at: string;
  fetched: boolean;
}
export interface ResearchReport {
  title: string;
  question: string;
  generated_at: string;
  claims: ReportClaim[];
  sources: ReportSource[];
  key_findings: number[];
  open_questions: { question: string; why: string }[];
  critic: { outcome: string; model?: string | null; concerns: number; note?: string };
  stats: { sources_total: number; sources_cited: number; claims_total: number; claims_by_status: Record<string, number> };
}
export interface ReportBlock { kind: 'title' | 'h1' | 'h2' | 'p' | 'li'; text: string }

export interface ResearchDetail extends ResearchSummary {
  subquestions: { id: string; question: string; focus: string }[];
  report: ResearchReport | null;
  document: ReportBlock[] | null;
  report_error: string | null;
  run: { status: RunStatus; error: string | null } | null;
}

export interface ResearchSource {
  id: number;
  research_id: number;
  url: string;
  title: string;
  domain: string;
  published_at: string | null;
  snippet: string;
  fetched: boolean;
  carried_from_id: number | null;
  provenance: { step_id?: string; tool?: string; query?: string; at?: string; carried_from?: number }[];
  retrieved_at: string;
}
export interface ResearchSourceDetail extends ResearchSource { content: string | null }

export interface ResearchClaimItem {
  id: number;
  research_id: number;
  claim_text: string;
  kind: 'fact' | 'estimate';
  status: ClaimStatus;
  time_sensitive: boolean;
  section: string;
  supporting: ReportCitation[];
  contradicting: ReportCitation[];
  independent_domains: number;
  note: string;
  challenge: string | null;
  created_at: string;
}

export type ExportFormat = 'md' | 'docx' | 'pdf';
