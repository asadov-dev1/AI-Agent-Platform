import { buildApiUrl } from '@/lib/api/client';
import type {
  ClaimStatus,
  ExportFormat,
  ResearchClaimItem,
  ResearchDepth,
  ResearchDetail,
  ResearchSource,
  ResearchSourceDetail,
  ResearchSummary,
  RunBudget,
} from '@/types/platform';
import type { AuthenticatedRequest } from '@/lib/api/platform';

type Req = AuthenticatedRequest;
const get = <T,>(r: Req, path: string) => r<T>(path, { method: 'GET' });

export interface ResearchOptions {
  project_id?: number | null;
  depth?: ResearchDepth;
  budget?: Partial<RunBudget>;
  require_plan_approval?: boolean;
  critic_model?: string | null;
}

const qs = (params: Record<string, string | number | undefined | null>): string => {
  const out = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') out.set(k, String(v)); });
  const text = out.toString();
  return text ? `?${text}` : '';
};

export const startResearch = (r: Req, question: string, options: ResearchOptions = {}) =>
  r<ResearchSummary>('/api/v1/research', {
    method: 'POST',
    json: {
      question,
      project_id: options.project_id ?? null,
      depth: options.depth ?? 'standard',
      budget: options.budget ?? {},
      ...(options.require_plan_approval === undefined ? {} : { require_plan_approval: options.require_plan_approval }),
      ...(options.critic_model ? { critic_model: options.critic_model } : {}),
    },
  });
export const listResearch = (r: Req, q?: string) => get<ResearchSummary[]>(r, `/api/v1/research${qs({ limit: 50, q })}`);
export const getResearch = (r: Req, id: number) => get<ResearchDetail>(r, `/api/v1/research/${id}`);
export const listResearchSources = (r: Req, id: number) => get<ResearchSource[]>(r, `/api/v1/research/${id}/sources`);
export const updateResearch = (r: Req, id: number, options: ResearchOptions & { question?: string } = {}) =>
  r<ResearchSummary>(`/api/v1/research/${id}/update`, {
    method: 'POST',
    json: {
      ...(options.question ? { question: options.question } : {}),
      ...(options.depth ? { depth: options.depth } : {}),
      budget: options.budget ?? {},
      ...(options.require_plan_approval === undefined ? {} : { require_plan_approval: options.require_plan_approval }),
    },
  });
export const renameResearch = (r: Req, id: number, title: string) =>
  r<ResearchSummary>(`/api/v1/research/${id}`, { method: 'PATCH', json: { title } });
export const deleteResearch = (r: Req, id: number) => r<void>(`/api/v1/research/${id}`, { method: 'DELETE' });

// --- library & evidence search ---------------------------------------------------
export const searchSources = (r: Req, filters: { q?: string; domain?: string; research_id?: number }) =>
  get<ResearchSource[]>(r, `/api/v1/research/sources${qs({ limit: 50, ...filters })}`);
export const getSource = (r: Req, id: number) => get<ResearchSourceDetail>(r, `/api/v1/research/sources/${id}`);
export const searchClaims = (r: Req, filters: { q?: string; status?: ClaimStatus; research_id?: number }) =>
  get<ResearchClaimItem[]>(r, `/api/v1/research/claims${qs({ limit: 50, ...filters })}`);

// --- export (binary, authenticated) ----------------------------------------------
export function exportFilename(title: string, format: ExportFormat): string {
  const stem = title.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 60) || 'research-report';
  return `${stem}.${format}`;
}

/** Downloads an export with the session's bearer token. Retries once after
 *  refreshing the session when the token has expired. */
export async function fetchExport(
  id: number,
  format: ExportFormat,
  auth: { getAccessToken: () => string | null; refreshSession: () => Promise<void> },
): Promise<Blob> {
  const call = (token: string | null) => fetch(buildApiUrl(`/api/v1/research/${id}/export?format=${format}`), {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    cache: 'no-store',
  });
  let response = await call(auth.getAccessToken());
  if (response.status === 401) {
    await auth.refreshSession();
    response = await call(auth.getAccessToken());
  }
  if (!response.ok) {
    let message = 'The export could not be created.';
    try { message = ((await response.json()) as { message?: string }).message ?? message; } catch { /* keep default */ }
    throw new Error(message);
  }
  return response.blob();
}
