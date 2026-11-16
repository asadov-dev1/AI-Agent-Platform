import type { AuthenticatedRequest } from '@/lib/api/platform';
import type {
  CodeCommand, CodeProject, CodeTask, CodeTaskKind, Dependencies, FileContent, GitConnection, RepositoryInfo, Review,
  RunProfile, SearchHit, SymbolInfo, TaskDiff, Trace, TreeEntry,
} from '@/types/code';
import type { RunBudget } from '@/types/platform';

type Req = AuthenticatedRequest;
const base = '/api/v1/code';
const get = <T,>(r: Req, path: string) => r<T>(path, { method: 'GET' });
const post = <T,>(r: Req, path: string, json?: unknown) => r<T>(path, json === undefined ? { method: 'POST' } : { method: 'POST', json });
const qs = (params: Record<string, string | number | undefined | null>): string => {
  const out = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') out.set(k, String(v)); });
  const text = out.toString();
  return text ? `?${text}` : '';
};

// --- connections ------------------------------------------------------------------
export const listConnections = (r: Req) => get<GitConnection[]>(r, `${base}/connections`);
export const connectAccount = (r: Req, host: string, token: string) => post<GitConnection>(r, `${base}/connections`, { host, token });
export const deleteConnection = (r: Req, id: number) => r<void>(`${base}/connections/${id}`, { method: 'DELETE' });
export const listRepositories = (r: Req, id: number) => get<RepositoryInfo[]>(r, `${base}/connections/${id}/repositories`);

// --- projects ---------------------------------------------------------------------
export const listCodeProjects = (r: Req) => get<CodeProject[]>(r, `${base}/projects?limit=100`);
export const getCodeProject = (r: Req, id: number) => get<CodeProject>(r, `${base}/projects/${id}`);
export const createCodeProject = (r: Req, body: { project_id: number; repo_url: string; connection_id?: number | null; branch?: string }) =>
  post<CodeProject>(r, `${base}/projects`, { ...body, connection_id: body.connection_id ?? null });
export const deleteCodeProject = (r: Req, id: number) => r<void>(`${base}/projects/${id}`, { method: 'DELETE' });
export const reindexProject = (r: Req, id: number) => post<CodeProject>(r, `${base}/projects/${id}/reindex`);
export const syncProject = (r: Req, id: number) => post<CodeProject>(r, `${base}/projects/${id}/sync`);

// --- browsing & intelligence --------------------------------------------------------
export const projectTree = (r: Req, id: number, path = '') => get<TreeEntry[]>(r, `${base}/projects/${id}/tree${qs({ path })}`);
export const projectFile = (r: Req, id: number, path: string) => get<FileContent>(r, `${base}/projects/${id}/file${qs({ path })}`);
export const searchCode = (r: Req, id: number, q: string) => get<SearchHit[]>(r, `${base}/projects/${id}/search${qs({ q })}`);
export const findSymbols = (r: Req, id: number, name: string) => get<SymbolInfo[]>(r, `${base}/projects/${id}/symbols${qs({ name })}`);
export const traceSymbol = (r: Req, id: number, name: string) => get<Trace>(r, `${base}/projects/${id}/trace${qs({ name })}`);
export const fileDependencies = (r: Req, id: number, path: string) => get<Dependencies>(r, `${base}/projects/${id}/dependencies${qs({ path })}`);

// --- tasks -----------------------------------------------------------------------------
export interface TaskOptions {
  code_project_id: number; title: string; description: string; kind: CodeTaskKind; start_agents: boolean;
  budget?: Partial<RunBudget>; require_plan_approval?: boolean; critic_model?: string | null;
}
export const listCodeTasks = (r: Req, codeProjectId?: number) => get<CodeTask[]>(r, `${base}/tasks${qs({ code_project_id: codeProjectId, limit: 50 })}`);
export const getCodeTask = (r: Req, id: number) => get<CodeTask>(r, `${base}/tasks/${id}`);
export const createCodeTask = (r: Req, options: TaskOptions) =>
  post<CodeTask>(r, `${base}/tasks`, { ...options, budget: options.budget ?? {}, critic_model: options.critic_model ?? null });
export const taskTree = (r: Req, id: number, path = '') => get<TreeEntry[]>(r, `${base}/tasks/${id}/tree${qs({ path })}`);
export const taskFile = (r: Req, id: number, path: string) => get<FileContent>(r, `${base}/tasks/${id}/file${qs({ path })}`);
export const writeTaskFile = (r: Req, id: number, path: string, content: string) =>
  r<FileContent>(`${base}/tasks/${id}/file${qs({ path })}`, { method: 'PUT', json: { content } });
export const deleteTaskFile = (r: Req, id: number, path: string) => r<void>(`${base}/tasks/${id}/file${qs({ path })}`, { method: 'DELETE' });
export const taskDiff = (r: Req, id: number) => get<TaskDiff>(r, `${base}/tasks/${id}/diff`);
export const commitTask = (r: Req, id: number, message: string, acknowledge: boolean) =>
  post<{ commit: string; review_verdict: string }>(r, `${base}/tasks/${id}/commit`, { message, acknowledge_findings: acknowledge });
export const rollbackTask = (r: Req, id: number, mode: 'uncommitted' | 'to_commit', commit?: string) =>
  post<CodeTask>(r, `${base}/tasks/${id}/rollback`, { mode, ...(commit ? { commit } : {}) });
export const discardTask = (r: Req, id: number) => post<CodeTask>(r, `${base}/tasks/${id}/discard`);
export const runCommand = (r: Req, id: number, profile: RunProfile, params: Record<string, unknown> = {}) =>
  post<CodeCommand>(r, `${base}/tasks/${id}/run`, { profile, params });
export const listCommands = (r: Req, id: number) => get<CodeCommand[]>(r, `${base}/tasks/${id}/commands`);
export const reviewTask = (r: Req, id: number, options: { use_model: boolean; include_tests: boolean; check_upstream: boolean }) =>
  post<Review>(r, `${base}/tasks/${id}/review`, options);
export const listReviews = (r: Req, id: number) => get<Review[]>(r, `${base}/tasks/${id}/reviews`);
export const approveTask = (r: Req, id: number, commit: string, acknowledgeSensitive: boolean, acceptBlocked: boolean) =>
  post<CodeTask>(r, `${base}/tasks/${id}/approve`, { commit, acknowledge_sensitive: acknowledgeSensitive, accept_blocked: acceptBlocked });
export const revokeApproval = (r: Req, id: number) => post<CodeTask>(r, `${base}/tasks/${id}/approval/revoke`);
export const preparePullRequest = (r: Req, id: number) => post<CodeTask>(r, `${base}/tasks/${id}/pull-request`);
export const editPullRequest = (r: Req, id: number, title: string, body: string) =>
  r<CodeTask>(`${base}/tasks/${id}/pull-request`, { method: 'PUT', json: { title, body } });
export const publishTask = (r: Req, id: number, commit: string) => post<CodeTask>(r, `${base}/tasks/${id}/publish`, { commit, draft: true });
