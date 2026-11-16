import type { AuthenticatedRequest } from '@/lib/api/platform';
import type {
  AutonomousProject,
  AutonomousProjectDetail,
  AutonomousProjectInput,
  Insight,
  PerformanceSummary,
} from '@/types/autonomy';

type Req = AuthenticatedRequest;
const BASE = '/api/v1/autonomy';

export const listAutonomousProjects = (r: Req) =>
  r<AutonomousProject[]>(`${BASE}/projects?limit=30`, { method: 'GET' });
export const getAutonomousProject = (r: Req, id: number) =>
  r<AutonomousProjectDetail>(`${BASE}/projects/${id}`, { method: 'GET' });
export const createAutonomousProject = (r: Req, input: AutonomousProjectInput) =>
  r<AutonomousProjectDetail>(`${BASE}/projects`, { method: 'POST', json: input });
export const projectAction = (r: Req, id: number, action: 'pause' | 'resume' | 'cancel') =>
  r<AutonomousProjectDetail>(`${BASE}/projects/${id}/${action}`, { method: 'POST' });
export const updateProjectBudget = (r: Req, id: number, budget: { max_tokens?: number; max_cost_usd?: number }) =>
  r<AutonomousProjectDetail>(`${BASE}/projects/${id}`, { method: 'PATCH', json: { budget } });
export const milestoneAction = (
  r: Req, id: number, milestoneId: string, action: 'approve' | 'reject' | 'retry' | 'skip',
) => r<AutonomousProjectDetail>(`${BASE}/projects/${id}/milestones/${encodeURIComponent(milestoneId)}/${action}`, { method: 'POST' });

export const getPerformance = (r: Req, days = 30) =>
  r<PerformanceSummary>(`${BASE}/performance?days=${days}`, { method: 'GET' });
export const getInsights = (r: Req, projectId?: number) =>
  r<Insight[]>(`${BASE}/insights${projectId ? `?project_id=${projectId}` : ''}`, { method: 'GET' });
