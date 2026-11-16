import type { AuthenticatedRequest } from '@/lib/api/client';

type Req = AuthenticatedRequest;
const get = <T,>(r: Req, path: string) => r<T>(path, { method: 'GET' });
const send = <T,>(r: Req, method: string, path: string, json?: unknown) =>
  r<T>(path, json === undefined ? { method } : { method, json });

export type OrgRole = 'owner' | 'admin' | 'developer' | 'member' | 'viewer';
export type AssignableRole = Exclude<OrgRole, 'owner'>;
export type ShareType = 'agent' | 'workflow' | 'goal' | 'knowledge';

export interface Organization {
  id: number; name: string; slug: string; status: string; owner_id: number; role: OrgRole;
  permissions: string[]; require_mfa: boolean; session_max_age_hours: number | null; created_at: string;
}
export interface OrgMember { user_id: number; username: string; role: OrgRole; joined_at: string }
export interface MemberActivity {
  user_id: number; username: string; role: OrgRole; audit_events: number; last_event_at: string | null;
  tokens: number; cost_usd: string | number; requests: number;
}
export interface Invitation {
  id: number; organization_id: number; organization_name: string | null; invitee_user_id: number;
  invitee_username: string | null; role: string; status: string; expires_at: string; created_at: string;
}
export interface OrgWorkspace {
  id: number; name: string; description: string | null; owner_id: number; organization_id: number;
  visibility: 'private' | 'organization';
}
export interface OrgProject { id: number; workspace_id: number; name: string; description: string | null; owner_id: number }
export interface OrgPolicies {
  agent_policy_mode: 'open' | 'allowlist'; allowed_agents: string[];
  integration_policy_mode: 'open' | 'allowlist'; allowed_integrations: string[];
}
export interface OrgQuota {
  monthly_token_limit: number; monthly_tokens_used: number; monthly_cost_limit_usd: string; monthly_cost_used_usd: string;
  daily_message_limit: number; daily_messages_used: number; member_daily_message_limit: number;
  member_daily_messages_used: number | null; exceeded: string | null;
}
export interface OrgQuotaInput {
  monthly_token_limit: number | null; monthly_cost_limit_usd: string | null;
  daily_message_limit: number | null; member_daily_message_limit: number | null;
}
export interface OrgUsage {
  period_days: number; total_tokens: number; total_cost_usd: string; messages: number;
  by_member: Array<{ user_id: number; username: string; tokens: number; cost_usd: string; requests: number }>;
  by_day: Array<{ day: string; tokens: number; cost_usd: string; requests: number }>;
}
export interface AuditEntry {
  id: number; actor_user_id: number | null; action: string; resource_type: string | null; resource_id: string | null;
  outcome: 'success' | 'failure' | 'denied'; ip_address: string | null; details: Record<string, unknown>; created_at: string;
}
export interface SharedResource {
  resource_type: ShareType; resource_id: number; name: string; description: string | null; shared_by: number; shared_at: string;
}
export interface SsoConfig {
  issuer: string; client_id: string; client_secret_set: boolean; allowed_email_domains: string[];
  default_role: AssignableRole; enabled: boolean;
}
export interface SsoConfigInput {
  issuer: string; client_id: string; client_secret?: string; allowed_email_domains: string[];
  default_role: AssignableRole; enabled: boolean;
}
export interface MfaStatus { enabled: boolean; pending_setup: boolean; recovery_codes_remaining: number; required_by_organization: boolean }
export interface AuthSession { session_id: string; started_at: string; last_active_at: string; device_id: number | null }

const base = (id: number) => `/api/v1/organizations/${id}`;

export const listOrganizations = (r: Req) => get<Organization[]>(r, '/api/v1/organizations');
export const createOrganization = (r: Req, name: string, slug?: string) =>
  send<Organization>(r, 'POST', '/api/v1/organizations', { name, ...(slug ? { slug } : {}) });
export const getOrganization = (r: Req, id: number) => get<Organization>(r, base(id));
export const updateOrganization = (r: Req, id: number, name: string) => send<Organization>(r, 'PATCH', base(id), { name });
export const deleteOrganization = (r: Req, id: number, slug: string, password: string) =>
  send<void>(r, 'POST', `${base(id)}/delete`, { slug, password });
export const transferOwnership = (r: Req, id: number, newOwnerId: number, password: string) =>
  send<Organization>(r, 'POST', `${base(id)}/ownership-transfer`, { new_owner_id: newOwnerId, password });

export const listMembers = (r: Req, id: number) => get<OrgMember[]>(r, `${base(id)}/members?limit=200`);
export const changeMemberRole = (r: Req, id: number, userId: number, role: AssignableRole) =>
  send<OrgMember>(r, 'PATCH', `${base(id)}/members/${userId}`, { role });
export const removeMember = (r: Req, id: number, userId: number) => send<void>(r, 'DELETE', `${base(id)}/members/${userId}`);
export const memberActivity = (r: Req, id: number, days = 30) => get<MemberActivity[]>(r, `${base(id)}/members-activity?days=${days}`);

export const inviteMember = (r: Req, id: number, username: string, role: AssignableRole) =>
  send<Invitation>(r, 'POST', `${base(id)}/invitations`, { username, role });
export const listOrgInvitations = (r: Req, id: number) => get<Invitation[]>(r, `${base(id)}/invitations`);
export const revokeInvitation = (r: Req, id: number, invitationId: number) =>
  send<void>(r, 'DELETE', `${base(id)}/invitations/${invitationId}`);
export const listMyInvitations = (r: Req) => get<Invitation[]>(r, '/api/v1/organization-invitations');
export const acceptInvitation = (r: Req, invitationId: number) =>
  send<Organization>(r, 'POST', `/api/v1/organization-invitations/${invitationId}/accept`);
export const declineInvitation = (r: Req, invitationId: number) =>
  send<void>(r, 'POST', `/api/v1/organization-invitations/${invitationId}/decline`);

export const listOrgWorkspaces = (r: Req, id: number) => get<OrgWorkspace[]>(r, `${base(id)}/workspaces`);
export const createOrgWorkspace = (r: Req, id: number, body: { name: string; description?: string; visibility: 'private' | 'organization' }) =>
  send<OrgWorkspace>(r, 'POST', `${base(id)}/workspaces`, body);
export const setWorkspaceVisibility = (r: Req, id: number, workspaceId: number, visibility: 'private' | 'organization') =>
  send<OrgWorkspace>(r, 'PATCH', `${base(id)}/workspaces/${workspaceId}`, { visibility });
export const createOrgProject = (r: Req, id: number, workspaceId: number, name: string) =>
  send<OrgProject>(r, 'POST', `${base(id)}/workspaces/${workspaceId}/projects`, { name });

export const getPolicies = (r: Req, id: number) => get<OrgPolicies>(r, `${base(id)}/policies`);
export const setPolicies = (r: Req, id: number, body: Partial<OrgPolicies>) => send<OrgPolicies>(r, 'PUT', `${base(id)}/policies`, body);
export const setSecurity = (r: Req, id: number, body: { require_mfa?: boolean; session_max_age_hours?: number; clear_session_limit?: boolean }) =>
  send<Organization>(r, 'PUT', `${base(id)}/security`, body);
export const getQuota = (r: Req, id: number) => get<OrgQuota>(r, `${base(id)}/quota`);
export const setQuota = (r: Req, id: number, body: OrgQuotaInput) => send<OrgQuota>(r, 'PUT', `${base(id)}/quota`, body);
export const getUsage = (r: Req, id: number, days = 30) => get<OrgUsage>(r, `${base(id)}/usage?days=${days}`);

export const listAudit = (r: Req, id: number, f: { action?: string; outcome?: string; before_id?: number } = {}) => {
  const p = new URLSearchParams({ limit: '50' });
  if (f.action) p.set('action', f.action);
  if (f.outcome) p.set('outcome', f.outcome);
  if (f.before_id) p.set('before_id', String(f.before_id));
  return get<AuditEntry[]>(r, `${base(id)}/audit?${p.toString()}`);
};

export const listShared = (r: Req, id: number, type: ShareType) => get<SharedResource[]>(r, `${base(id)}/shared/${type}`);
export const shareResource = (r: Req, id: number, type: ShareType, resourceId: number) =>
  send<SharedResource>(r, 'POST', `${base(id)}/shared`, { resource_type: type, resource_id: resourceId });
export const unshareResource = (r: Req, id: number, type: ShareType, resourceId: number) =>
  send<void>(r, 'DELETE', `${base(id)}/shared/${type}/${resourceId}`);
export const cloneSharedWorkflow = (r: Req, id: number, workflowId: number) =>
  send<{ workflow_id: number; name: string }>(r, 'POST', `${base(id)}/shared/workflow/${workflowId}/clone`);

export const getSso = (r: Req, id: number) => get<SsoConfig | null>(r, `${base(id)}/sso`);
export const putSso = (r: Req, id: number, body: SsoConfigInput) => send<SsoConfig>(r, 'PUT', `${base(id)}/sso`, body);
export const deleteSso = (r: Req, id: number) => send<void>(r, 'DELETE', `${base(id)}/sso`);

export const getMfaStatus = (r: Req) => get<MfaStatus>(r, '/api/v1/auth/mfa');
export const mfaSetup = (r: Req) => send<{ secret: string; otpauth_uri: string }>(r, 'POST', '/api/v1/auth/mfa/setup');
export const mfaEnable = (r: Req, code: string) => send<{ recovery_codes: string[] }>(r, 'POST', '/api/v1/auth/mfa/enable', { code });
export const mfaDisable = (r: Req, password: string, code: string) => send<void>(r, 'POST', '/api/v1/auth/mfa/disable', { password, code });
export const mfaRecoveryCodes = (r: Req, code: string) => send<{ recovery_codes: string[] }>(r, 'POST', '/api/v1/auth/mfa/recovery-codes', { code });
export const listAuthSessions = (r: Req) => get<AuthSession[]>(r, '/api/v1/auth/sessions');
export const revokeAuthSession = (r: Req, sessionId: string) => send<void>(r, 'DELETE', `/api/v1/auth/sessions/${encodeURIComponent(sessionId)}`);
export const revokeAllAuthSessions = (r: Req) => send<void>(r, 'DELETE', '/api/v1/auth/sessions');

/** Whether a role may perform an action is decided by the server; the UI only hides what it knows will 403. */
export const can = (org: Organization, permission: string): boolean => org.permissions.includes(permission);

/** The caller's own proactive goals -- candidates for sharing with an organization. */
export const listMyGoals = (r: Req) => get<Array<{ id: number; title: string }>>(r, '/api/v1/proactive/goals?limit=100');
