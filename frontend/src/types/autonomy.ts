// Types for the autonomy control center (backend: /api/v1/autonomy/*).

export type AutonomyStatus = 'active' | 'paused' | 'blocked' | 'completed' | 'cancelled';
export type MilestoneStatus =
  | 'pending' | 'awaiting_approval' | 'running' | 'completed' | 'failed' | 'skipped' | 'cancelled';

export interface Milestone {
  id: string;
  title: string;
  goal: string;
  depends_on: string[];
  requires_approval: boolean;
  status: MilestoneStatus;
  run_id: number | null;
  run_status: string | null;
  attempts: number;
  summary: string | null;
  error: string | null;
  tokens: number;
  cost_usd: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface Checkpoint {
  at: string;
  kind: string;
  milestone: string | null;
  run_id: number | null;
  note: string;
  tokens: number | null;
}

export interface AutonomousProject {
  id: number;
  project_id: number | null;
  title: string;
  objective: string;
  status: AutonomyStatus;
  budget: { max_tokens?: number; max_cost_usd?: number } | null;
  config: Record<string, unknown> | null;
  total_tokens: number;
  cost_usd: string;
  error: string | null;
  milestones: Milestone[];
  progress: number;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export interface AutonomousProjectDetail extends AutonomousProject {
  checkpoints: Checkpoint[];
}

export interface MilestoneInput {
  id: string;
  title: string;
  goal: string;
  depends_on: string[];
  requires_approval: boolean;
}

export interface AutonomousProjectInput {
  title: string;
  objective: string;
  project_id: number | null;
  milestones: MilestoneInput[];
  budget: { max_tokens?: number; max_cost_usd?: number };
  require_plan_approval: boolean;
}

export interface PerformanceBucket {
  steps: number;
  completion_rate: number | null;
  review_pass_rate: number | null;
  revision_rate: number | null;
  reliability: number | null;
  avg_latency_ms: number | null;
  avg_tokens: number | null;
}

export interface PerformanceSummary {
  window_days: number;
  runs: number;
  run_completion_rate: number | null;
  verification_first_pass_rate: number | null;
  avg_cost_usd: string | null;
  total_tokens: number;
  avg_duration_seconds: number | null;
  model_fallbacks: number;
  failure_causes: Record<string, number>;
  agents: Record<string, PerformanceBucket>;
  models: Record<string, PerformanceBucket>;
}

export interface Insight {
  kind: 'blocker' | 'missing_requirement' | 'risk' | 'next_action';
  severity: 'critical' | 'warning' | 'info';
  title: string;
  detail: string;
  resource_type: string;
  resource_id: number | null;
  action: { kind: string; label: string } | null;
}

export interface VerificationRequirement {
  requirement: string;
  met: boolean;
  evidence_type: string;
  evidence: string;
  gap: string;
}
