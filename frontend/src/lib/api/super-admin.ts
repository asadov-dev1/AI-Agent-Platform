import type { AuthenticatedRequest as Req } from '@/lib/api/client';

const S = '/api/v1/super-admin';
const qs = (params: Record<string, string | number | undefined | null>) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : '';
};
const post = <T,>(r: Req, path: string, json?: unknown) => r<T>(path, json === undefined ? { method: 'POST' } : { method: 'POST', json });

export interface SaUser {
  id: number; username: string; role: 'user' | 'admin' | 'superadmin'; is_active: boolean;
  must_change_password: boolean; deleted_at: string | null; created_at: string;
}
export interface SaUserDetail extends SaUser {
  mfa_enabled: boolean; active_sessions: number;
  api_keys: { id: number; name: string; prefix: string; scopes: string[]; revoked: boolean; expires_at: string | null; last_used_at: string | null }[];
  organizations: { id: number; name: string; status: string; role: string }[];
  usage_30d: { total_tokens: number; executions: number };
  recent_activity: { id: number; action: string; outcome: string; created_at: string }[];
}
export interface SaOrg { id: number; name: string; slug: string; status: string; owner_id: number; owner_username: string; members: number; require_mfa: boolean; created_at: string; deleted_at: string | null }
export interface SaJob { id: number; job_type: string; status: string; user_id: number | null; attempts: number; error: string | null; created_at: string; started_at: string | null; completed_at: string | null }
export interface SaExecution { id: number; conversation_id: number; user_id: number; status: string; agent: string | null; model: string | null; created_at: string; completed_at: string | null; recovery_count: number }
export interface SaAudit { id: number; actor_user_id: number | null; action: string; resource_type: string | null; resource_id: string | null; outcome: string; request_id: string | null; ip_address: string | null; details: Record<string, unknown>; created_at: string }
export interface SaContact { id: number; kind: string; name: string; email: string; subject: string; message: string; status: string; handled_by: number | null; created_at: string }
export interface SaSettings {
  feature_flags: Record<string, boolean>;
  registration: { mode: 'open' | 'closed'; message: string };
  maintenance: { enabled: boolean; message: string };
  announcement: { enabled: boolean; level: 'info' | 'warning' | 'critical'; message: string; audience: 'public' | 'app' | 'both' };
  model_policy: SaModelPolicy;
}
export interface SaModelPolicy { allowed_models: string[] | null; default_model: string | null; fallback_models: string[] | null }
export interface SaModelCatalog {
  configured_models: string[]; environment_default_model: string; environment_fallbacks: string[]; policy: SaModelPolicy;
  effective_default_model: string; effective_allowed_models: string[]; effective_fallbacks: string[];
}
export interface SaGrant {
  id: number; user_id: number; requested_by: number | null; requested_by_username: string | null; reason: string;
  duration_minutes: number; status: 'pending' | 'approved' | 'denied' | 'revoked' | 'expired';
  decided_at: string | null; expires_at: string | null; created_at: string;
}
export interface SaContent {
  id: number; kind: 'docs' | 'changelog'; slug: string; title: string; summary: string; body: string; version: number;
  published_version: number | null; published_at: string | null; updated_at: string; created_at: string;
}
export interface SaRevision { version: number; title: string; summary: string; body: string; created_by: number | null; created_at: string }
export type SaDashboard = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

export const saDashboard = (r: Req) => r<SaDashboard>(`${S}/dashboard`);
export const saUsers = (r: Req, p: { search?: string; status?: string; role?: string }) => r<SaUser[]>(`${S}/users${qs({ ...p, limit: 100 })}`);
export const saUser = (r: Req, id: number) => r<SaUserDetail>(`${S}/users/${id}`);
export const saSuspend = (r: Req, id: number, reason: string) => post<SaUser>(r, `${S}/users/${id}/suspend`, { reason });
export const saReactivate = (r: Req, id: number) => post<SaUser>(r, `${S}/users/${id}/reactivate`, {});
export const saDelete = (r: Req, id: number, confirm_username: string, reason: string) => post<SaUser>(r, `${S}/users/${id}/delete`, { confirm_username, reason });
export const saRestore = (r: Req, id: number) => post<SaUser>(r, `${S}/users/${id}/restore`);
export const saRevokeSessions = (r: Req, id: number) => post<{ sessions_ended: number }>(r, `${S}/users/${id}/revoke-sessions`);
export const saRevokeKeys = (r: Req, id: number) => post<{ api_keys_revoked: number }>(r, `${S}/users/${id}/revoke-api-keys`);
export const saForceReset = (r: Req, id: number) => post<{ temporary_password: string; sessions_ended: number }>(r, `${S}/users/${id}/force-password-reset`);
export const saSetRole = (r: Req, id: number, role: string) => r<SaUser>(`${S}/users/${id}/role`, { method: 'PUT', json: { role } });
export const saOrgs = (r: Req, p: { search?: string; status?: string }) => r<SaOrg[]>(`${S}/organizations${qs(p)}`);
export const saOrgAction = (r: Req, id: number, action: 'suspend' | 'reinstate') => post<void>(r, `/api/v1/admin/organizations/${id}/${action}`);
export const saJobs = (r: Req, p: { status?: string; job_type?: string }) => r<SaJob[]>(`${S}/jobs${qs(p)}`);
export const saJobAction = (r: Req, id: number, action: 'retry' | 'cancel') => post<{ id: number; status: string }>(r, `${S}/jobs/${id}/${action}`);
export const saExecutions = (r: Req, status?: string) => r<SaExecution[]>(`${S}/executions${qs({ status })}`);
export const saSettings = (r: Req) => r<SaSettings>(`${S}/settings`);
export const saPutSetting = <K extends keyof SaSettings>(r: Req, key: K, value: SaSettings[K]) => r<SaSettings[K]>(`${S}/settings/${key}`, { method: 'PUT', json: value });
export const saAudit = (r: Req, p: Record<string, string | number | undefined>) => r<SaAudit[]>(`${S}/audit${qs({ ...p, limit: 200 })}`);
export const saContacts = (r: Req, status?: string) => r<SaContact[]>(`${S}/contact-messages${qs({ status })}`);
export const saContactStatus = (r: Req, id: number, status: string) => post<SaContact>(r, `${S}/contact-messages/${id}/status`, { status });
export const saModels = (r: Req) => r<SaModelCatalog>(`${S}/models`);
export const saGrants = (r: Req, userId?: number) => r<SaGrant[]>(`${S}/support-access${qs({ user_id: userId })}`);
export const saRequestGrant = (r: Req, userId: number, reason: string, duration_minutes: number) =>
  post<SaGrant>(r, `${S}/users/${userId}/support-access`, { reason, duration_minutes });
export const saRevokeGrant = (r: Req, id: number) => post<SaGrant>(r, `${S}/support-access/${id}/revoke`);
export const saGrantConversations = (r: Req, id: number) =>
  r<{ id: number; title: string | null; created_at: string }[]>(`${S}/support-access/${id}/conversations`);
export const saGrantMessages = (r: Req, id: number, conversationId: number) =>
  r<{ id: number; role: string; content: string; status: string; created_at: string }[]>(`${S}/support-access/${id}/conversations/${conversationId}`);
export const saContentList = (r: Req) => r<SaContent[]>(`${S}/content`);
export const saContentCreate = (r: Req, body: { kind: string; slug: string; title: string; summary: string; body: string }) =>
  post<SaContent>(r, `${S}/content`, body);
export const saContentSave = (r: Req, id: number, body: { title: string; summary: string; body: string; expected_version: number }) =>
  r<SaContent>(`${S}/content/${id}`, { method: 'PUT', json: body });
export const saContentPublish = (r: Req, id: number, version?: number) => post<SaContent>(r, `${S}/content/${id}/publish`, { version: version ?? null });
export const saContentUnpublish = (r: Req, id: number) => post<SaContent>(r, `${S}/content/${id}/unpublish`);
export const saContentRevisions = (r: Req, id: number) => r<SaRevision[]>(`${S}/content/${id}/revisions`);
export const saContentRestore = (r: Req, id: number, version: number) => post<SaContent>(r, `${S}/content/${id}/restore`, { version });
export const saContentDelete = (r: Req, id: number) => r<void>(`${S}/content/${id}`, { method: 'DELETE' });
export interface SaProvider {
  id: number; slug: string; display_name: string; endpoint: string; api_key_hint: string; models: string[];
  model_ids: string[]; enabled: boolean; created_at: string; updated_at: string;
}
export interface SaProviderTest { ok: boolean; status: number | null; latency_ms: number | null; error: string | null; models: string[] }
export const saProviders = (r: Req) => r<SaProvider[]>(`${S}/providers`);
export const saProviderCreate = (r: Req, body: { slug: string; display_name: string; endpoint: string; api_key: string; models: string[] }) =>
  post<SaProvider>(r, `${S}/providers`, body);
export const saProviderUpdate = (r: Req, id: number, body: Partial<{ display_name: string; endpoint: string; api_key: string; models: string[]; enabled: boolean }>) =>
  r<SaProvider>(`${S}/providers/${id}`, { method: 'PATCH', json: body });
export const saProviderDelete = (r: Req, id: number) => r<void>(`${S}/providers/${id}`, { method: 'DELETE' });
export const saProviderTest = (r: Req, id: number, discover = false) => post<SaProviderTest>(r, `${S}/providers/${id}/test${discover ? '?discover=true' : ''}`);
