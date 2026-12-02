import type {
  AdminUser,
  ApprovalItem,
  AuditLogItem,
  CustomAgent,
  EvaluationCase,
  EvaluationRun,
  EvaluationSuite,
  GoalRunOptions,
  FileItem,
  KnowledgeSearchResult,
  LeaderboardEntry,
  MarketplaceAgent,
  Me,
  NotificationItem,
  QuotaStatus,
  RunBudget,
  SystemOverview,
  ToolCatalogItem,
  WorkflowItem,
  WorkflowRun,
  WorkflowStepDef,
  WorkflowTemplate,
} from '@/types/platform';

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;
type Req = AuthenticatedRequest;

const get = <T,>(request: Req, path: string, signal?: AbortSignal) => request<T>(path, { method: 'GET', signal });
const send = <T,>(request: Req, method: string, path: string, json?: unknown) =>
  request<T>(path, json === undefined ? { method } : { method, json });

// --- identity -------------------------------------------------------------
export const getMe = (r: Req) => get<Me>(r, '/api/v1/auth/me');

// --- notifications & approvals ---------------------------------------------
export const listNotifications = (r: Req, unreadOnly = false) =>
  get<NotificationItem[]>(r, `/api/v1/notifications?limit=50${unreadOnly ? '&unread_only=true' : ''}`);
export const getUnreadCount = (r: Req) => get<{ unread: number }>(r, '/api/v1/notifications/unread-count');
export const markNotificationRead = (r: Req, id: number) => send<{ unread: number }>(r, 'POST', `/api/v1/notifications/${id}/read`);
export const markAllNotificationsRead = (r: Req) => send<{ unread: number }>(r, 'POST', '/api/v1/notifications/read-all');
export const listApprovals = (r: Req, status?: string) =>
  get<ApprovalItem[]>(r, `/api/v1/approvals${status ? `?status=${status}` : ''}`);
export const decideApproval = (r: Req, id: number, decision: 'approve' | 'reject', reason?: string) =>
  send<ApprovalItem>(r, 'POST', `/api/v1/approvals/${id}/${decision}`, reason ? { reason } : {});
export const cancelExecution = (r: Req, id: number) => send<{ id: number; status: string }>(r, 'POST', `/api/v1/executions/${id}/cancel`);

// --- files -----------------------------------------------------------------
export const listFiles = (r: Req, projectId: number) => get<FileItem[]>(r, `/api/v1/projects/${projectId}/files?limit=100`);
export const getFile = (r: Req, id: number) => get<FileItem>(r, `/api/v1/files/${id}`);
export const getFileText = (r: Req, id: number) =>
  get<{ id: number; filename: string; status: string; text: string; truncated: boolean }>(r, `/api/v1/files/${id}/text`);
export const deleteFile = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/files/${id}`);
export const reprocessFile = (r: Req, id: number) => send<FileItem>(r, 'POST', `/api/v1/files/${id}/reprocess`);
export const searchProjectKnowledge = (r: Req, projectId: number, query: string, limit = 10) =>
  get<KnowledgeSearchResult>(r, `/api/v1/projects/${projectId}/knowledge/search?q=${encodeURIComponent(query)}&limit=${limit}`);
const UPLOAD_ATTEMPTS = 4;
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function isRetryableUpload(error: unknown): boolean {
  const status = (error as { status?: number } | null)?.status;
  // Network failures (no status) and transient server states retry;
  // validation / auth / quota errors (4xx other than 408/429) never do.
  return status === undefined ? !(error instanceof Error && error.message.startsWith('Authentication')) : status >= 500 || status === 408 || status === 429;
}

/** Upload with bounded exponential backoff; waits for connectivity between
 *  attempts so flaky mobile networks do not fail the upload outright. */
export async function uploadFile(r: Req, projectId: number, file: File): Promise<FileItem> {
  let lastError: unknown;
  // One key for every attempt of THIS upload: if a response is lost after the
  // server stored the file, the retry returns that file instead of a duplicate.
  const idempotencyKey = crypto.randomUUID().replace(/-/g, '');
  for (let attempt = 0; attempt < UPLOAD_ATTEMPTS; attempt += 1) {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      await new Promise<void>((resolve) => window.addEventListener('online', () => resolve(), { once: true }));
    }
    const body = new FormData();
    body.append('file', file);
    try {
      return await r<FileItem>(`/api/v1/projects/${projectId}/files`, { method: 'POST', body, headers: { 'Idempotency-Key': idempotencyKey } });
    } catch (error) {
      lastError = error;
      if (!isRetryableUpload(error) || attempt === UPLOAD_ATTEMPTS - 1) break;
      await sleep(800 * 2 ** attempt);
    }
  }
  throw lastError;
}

// --- agents & marketplace ---------------------------------------------------
export const listTools = (r: Req) => get<ToolCatalogItem[]>(r, '/api/v1/tools');
export const listMyAgents = (r: Req) => get<CustomAgent[]>(r, '/api/v1/agents/custom');
export interface AgentInput {
  name: string;
  description: string;
  system_prompt: string;
  allowed_tool_ids: string[];
  default_model: string | null;
}
export const createAgent = (r: Req, input: AgentInput) => send<CustomAgent>(r, 'POST', '/api/v1/agents/custom', input);
export const updateAgent = (r: Req, id: number, input: Partial<AgentInput>) =>
  send<CustomAgent>(r, 'PATCH', `/api/v1/agents/custom/${id}`, input);
export const deleteAgent = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/agents/custom/${id}`);
export const publishAgent = (r: Req, id: number) => send<CustomAgent>(r, 'POST', `/api/v1/agents/custom/${id}/publish`);
export const unpublishAgent = (r: Req, id: number) => send<CustomAgent>(r, 'POST', `/api/v1/agents/custom/${id}/unpublish`);
export const listMarketplace = (r: Req, search?: string) =>
  get<MarketplaceAgent[]>(r, `/api/v1/marketplace/agents${search ? `?search=${encodeURIComponent(search)}` : ''}`);
export const installAgent = (r: Req, id: number) => send<MarketplaceAgent>(r, 'POST', `/api/v1/marketplace/agents/${id}/install`);
export const uninstallAgent = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/marketplace/agents/${id}/install`);
export const listPendingReview = (r: Req) => get<CustomAgent[]>(r, '/api/v1/agents/moderation/pending');
export const reviewAgent = (r: Req, id: number, approve: boolean, note?: string) =>
  send<CustomAgent>(r, 'POST', `/api/v1/agents/moderation/${id}/review`, { approve, note: note || null });

// --- workflows ---------------------------------------------------------------
export const listWorkflows = (r: Req) => get<WorkflowItem[]>(r, '/api/v1/workflows');
export interface WorkflowInput {
  name: string;
  description: string;
  definition: { steps: WorkflowStepDef[] };
  is_enabled: boolean;
  schedule_interval_minutes: number | null;
  schedule_input: string | null;
  is_template?: boolean;
  trigger_event?: string | null;
  chain_source_id?: number | null;
  chain_on?: 'completed' | 'failed' | 'any' | null;
}
export const listWorkflowTemplates = (r: Req) => get<WorkflowTemplate[]>(r, '/api/v1/workflows/templates');
export const instantiateWorkflowTemplate = (r: Req, key: string) =>
  send<WorkflowItem>(r, 'POST', `/api/v1/workflows/templates/${encodeURIComponent(key)}/instantiate`);
export const duplicateWorkflow = (r: Req, id: number) => send<WorkflowItem>(r, 'POST', `/api/v1/workflows/${id}/duplicate`);
export const rotateWorkflowWebhook = (r: Req, id: number) =>
  send<{ url_path: string; secret: string }>(r, 'POST', `/api/v1/workflows/${id}/webhook`);
export const revokeWorkflowWebhook = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/workflows/${id}/webhook`);
export const emitWorkflowEvent = (r: Req, name: string, input: string) =>
  send<WorkflowRun[]>(r, 'POST', '/api/v1/workflows/events', { name, input });
export const createWorkflow = (r: Req, input: WorkflowInput) => send<WorkflowItem>(r, 'POST', '/api/v1/workflows', input);
export const updateWorkflow = (r: Req, id: number, input: Partial<WorkflowInput>) =>
  send<WorkflowItem>(r, 'PATCH', `/api/v1/workflows/${id}`, input);
export const deleteWorkflow = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/workflows/${id}`);
export const runWorkflow = (r: Req, id: number, input: string) =>
  send<WorkflowRun>(r, 'POST', `/api/v1/workflows/${id}/runs`, { input });
export const listWorkflowRuns = (r: Req, workflowId?: number, trigger?: 'manual' | 'schedule' | 'goal') =>
  get<WorkflowRun[]>(r, `/api/v1/workflow-runs?limit=30${workflowId ? `&workflow_id=${workflowId}` : ''}${trigger ? `&trigger=${trigger}` : ''}`);
export const getWorkflowRun = (r: Req, id: number) => get<WorkflowRun>(r, `/api/v1/workflow-runs/${id}`);
export const startGoalRun = (r: Req, goal: string, projectId: number | null, options: GoalRunOptions = {}) =>
  send<WorkflowRun>(r, 'POST', '/api/v1/workflow-runs/goal', {
    goal,
    project_id: projectId,
    budget: options.budget ?? {},
    ...(options.require_plan_approval === undefined ? {} : { require_plan_approval: options.require_plan_approval }),
    ...(options.critic_model ? { critic_model: options.critic_model } : {}),
  });
export const editGoalPlan = (r: Req, id: number, steps: WorkflowStepDef[]) =>
  send<WorkflowRun>(r, 'PUT', `/api/v1/workflow-runs/${id}/plan`, { definition: { steps } });
export const decideGoalPlan = (r: Req, id: number, decision: 'approve' | 'reject', reason?: string) =>
  send<WorkflowRun>(r, 'POST', `/api/v1/workflow-runs/${id}/plan/${decision}`, reason ? { reason } : {});
export const pauseWorkflowRun = (r: Req, id: number) => send<WorkflowRun>(r, 'POST', `/api/v1/workflow-runs/${id}/pause`);
export const resumeWorkflowRun = (r: Req, id: number) => send<WorkflowRun>(r, 'POST', `/api/v1/workflow-runs/${id}/resume`);
export const retryWorkflowRun = (r: Req, id: number, budget?: Partial<RunBudget>) =>
  send<WorkflowRun>(r, 'POST', `/api/v1/workflow-runs/${id}/retry`, budget ? { budget } : undefined);
export const cancelWorkflowRun = (r: Req, id: number) => send<WorkflowRun>(r, 'POST', `/api/v1/workflow-runs/${id}/cancel`);

// --- evaluations ---------------------------------------------------------------
export const listSuites = (r: Req) => get<EvaluationSuite[]>(r, '/api/v1/evaluations/suites');
export const createSuite = (r: Req, name: string, description: string, cases: EvaluationCase[]) =>
  send<EvaluationSuite>(r, 'POST', '/api/v1/evaluations/suites', { name, description, cases });
export const deleteSuite = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/evaluations/suites/${id}`);
export const startEvaluation = (r: Req, suiteId: number, agentId: string, model: string | null) =>
  send<EvaluationRun>(r, 'POST', `/api/v1/evaluations/suites/${suiteId}/runs`, { agent_id: agentId, model });
export const listEvaluationRuns = (r: Req, suiteId?: number) =>
  get<EvaluationRun[]>(r, `/api/v1/evaluations/runs?limit=30${suiteId ? `&suite_id=${suiteId}` : ''}`);
export const getEvaluationRun = (r: Req, id: number) => get<EvaluationRun>(r, `/api/v1/evaluations/runs/${id}`);
export const cancelEvaluationRun = (r: Req, id: number) => send<EvaluationRun>(r, 'POST', `/api/v1/evaluations/runs/${id}/cancel`);
export const getLeaderboard = (r: Req, suiteId: number) =>
  get<LeaderboardEntry[]>(r, `/api/v1/evaluations/suites/${suiteId}/leaderboard`);

// --- admin ------------------------------------------------------------------
export const getOverview = (r: Req) => get<SystemOverview>(r, '/api/v1/admin/overview');
export const listAdminUsers = (r: Req, search?: string) =>
  get<AdminUser[]>(r, `/api/v1/admin/users?limit=100${search ? `&search=${encodeURIComponent(search)}` : ''}`);
export const updateAdminUser = (r: Req, id: number, change: { role?: 'user' | 'admin'; is_active?: boolean }) =>
  send<AdminUser>(r, 'PATCH', `/api/v1/admin/users/${id}`, change);
export const getUserQuota = (r: Req, id: number) => get<QuotaStatus>(r, `/api/v1/admin/users/${id}/quota`);
export const setUserQuota = (
  r: Req,
  id: number,
  limits: { monthly_token_limit: number | null; monthly_cost_limit_usd: string | null; daily_message_limit: number | null },
) => send<QuotaStatus>(r, 'PUT', `/api/v1/admin/users/${id}/quota`, limits);
export const listAuditLogs = (r: Req, filters: { action?: string; outcome?: string }) => {
  const params = new URLSearchParams({ limit: '100' });
  if (filters.action) params.set('action', filters.action);
  if (filters.outcome) params.set('outcome', filters.outcome);
  return get<AuditLogItem[]>(r, `/api/v1/admin/audit-logs?${params.toString()}`);
};
export const getPlatformMetrics = (r: Req, sinceHours: number) =>
  get<Record<string, unknown>>(r, `/api/v1/admin/metrics/summary?since_hours=${sinceHours}`);
export const getMyQuota = (r: Req) => get<QuotaStatus>(r, '/api/v1/usage/quota');

export const changePassword = (r: Req, currentPassword: string, newPassword: string) =>
  send<void>(r, 'POST', '/api/v1/auth/password', { current_password: currentPassword, new_password: newPassword });
