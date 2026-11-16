import type { AuthenticatedRequest } from '@/lib/api/client';

export type ExtensionAction = 'summarize' | 'explain' | 'ask' | 'research' | 'save_memory' | 'send_project';

/** What each action does, shown at consent time. `ask` is only reachable from the side panel composer. */
export const ACTION_LABELS: Record<ExtensionAction, string> = {
  summarize: 'Summarize selected text or a page',
  explain: 'Explain selected text or a page',
  ask: 'Ask a question about a selection or page',
  research: 'Start research from a selection or page',
  save_memory: 'Save a selection or page to memory',
  send_project: 'Send a selection or page to a project',
};
export const ALL_ACTIONS = Object.keys(ACTION_LABELS) as ExtensionAction[];

export interface Permissions { actions: ExtensionAction[]; page_content: boolean }
export type DomainRule = 'allow' | 'block';

export interface ExtensionConnection {
  id: number;
  browser: 'chrome' | 'firefox';
  device_name: string;
  extension_version: string | null;
  permissions: Permissions;
  domain_rules: Record<string, DomainRule>;
  status: 'active' | 'revoked' | 'key_expired';
  action_count: number;
  last_used_at: string | null;
  created_at: string;
  revoked_at: string | null;
  key_expires_at: string | null;
}
export interface PairingInfo {
  browser: string; device_name: string; extension_version: string | null; expires_at: string; requested_from_ip: string | null;
}
export interface ActivityEntry { id: number; action: string; outcome: string; details: Record<string, unknown>; created_at: string }

export const describePairing = (r: AuthenticatedRequest, code: string) =>
  r<PairingInfo>(`/api/v1/extension/pairing/${encodeURIComponent(code)}`);
export const decidePairing = (r: AuthenticatedRequest, code: string, body: { approve: boolean; actions?: ExtensionAction[]; page_content?: boolean }) =>
  r<{ status: string }>(`/api/v1/extension/pairing/${encodeURIComponent(code)}/decision`, { method: 'POST', json: body });
export const listConnections = (r: AuthenticatedRequest) => r<ExtensionConnection[]>('/api/v1/extension/connections');
export const updateConnection = (r: AuthenticatedRequest, id: number, body: {
  actions?: ExtensionAction[]; page_content?: boolean; domain_rules?: Record<string, DomainRule>;
}) => r<ExtensionConnection>(`/api/v1/extension/connections/${id}`, { method: 'PATCH', json: body });
export const revokeConnection = (r: AuthenticatedRequest, id: number) =>
  r<void>(`/api/v1/extension/connections/${id}`, { method: 'DELETE' });
export const listActivity = (r: AuthenticatedRequest, id: number) =>
  r<ActivityEntry[]>(`/api/v1/extension/connections/${id}/activity?limit=50`);

const ACTIVITY_LABELS: Record<string, string> = {
  'extension.connected': 'Connected',
  'extension.action': 'Action sent',
  'extension.action_denied': 'Action refused',
  'extension.permissions_update': 'Permissions changed',
  'extension.revoked': 'Revoked',
};
/** One human-readable line per audit entry. Never includes page content: the audit record has none. */
export function describeActivity(e: ActivityEntry): string {
  const label = ACTIVITY_LABELS[e.action] ?? e.action;
  const d = e.details;
  if (e.action === 'extension.action') return `${label}: ${String(d.action ?? '').replace('_', ' ')} from ${String(d.host ?? 'unknown site')}`;
  if (e.action === 'extension.action_denied') return `${label}: ${String(d.reason ?? '').replaceAll('_', ' ')}${d.host ? ` (${String(d.host)})` : ''}`;
  return label;
}
