import type { AuthenticatedRequest } from '@/lib/api/client';

export type Severity = 'info' | 'warning' | 'critical';
export type MonitorKind = 'web' | 'api' | 'research';

export interface MonitorConfig {
  min_change_ratio?: number;
  keywords?: string[];
  absent_keywords?: string[];
  keyword_severity?: Severity;
  failure_threshold?: number;
}

export interface Monitor {
  id: number;
  name: string;
  kind: MonitorKind;
  target: string;
  config: MonitorConfig;
  interval_minutes: number;
  status: string;
  trigger_event: string | null;
  goal_id: number | null;
  next_run_at: string | null;
  last_checked_at: string | null;
  last_changed_at: string | null;
  consecutive_failures: number;
  check_count: number;
  created_at: string;
}

export interface MonitorCheck {
  id: number;
  ok: boolean;
  changed: boolean;
  triggered: boolean;
  severity: Severity;
  summary: string;
  error: string | null;
  notified: boolean;
  created_at: string;
}

export interface ProactiveGoal {
  id: number;
  title: string;
  description: string;
  run_prompt: string | null;
  importance: number;
  deadline_at: string | null;
  status: string;
  progress: number;
  interval_minutes: number | null;
  next_run_at: string | null;
  last_run_at: string | null;
  last_run_id: number | null;
  run_count: number;
  created_at: string;
}

export interface PriorityItem { goal: ProactiveGoal; score: number; reasons: string[] }

export interface NotificationPreferences {
  in_app_enabled: boolean;
  min_severity: Severity;
  muted_kinds: string[];
  timezone: string;
  quiet_enabled: boolean;
  quiet_start_minute: number;
  quiet_end_minute: number;
  critical_bypass_quiet: boolean;
  max_per_hour: number;
  email_enabled: boolean;
  email_min_severity: Severity;
  // read-only
  email_address?: string | null;
  email_verified?: boolean;
  email_available?: boolean;
}

const P = '/api/v1/proactive';

export const listMonitors = (r: AuthenticatedRequest) => r<Monitor[]>(`${P}/monitors?limit=100`);
export const createMonitor = (r: AuthenticatedRequest, body: {
  name: string; kind: MonitorKind; target: string; interval_minutes: number; config?: MonitorConfig;
  goal_id?: number | null;
}) => r<Monitor>(`${P}/monitors`, { method: 'POST', json: body });
export const monitorAction = (r: AuthenticatedRequest, id: number, action: 'pause' | 'resume' | 'cancel' | 'check') =>
  r<Monitor>(`${P}/monitors/${id}/${action}`, { method: 'POST' });
export const monitorChecks = (r: AuthenticatedRequest, id: number) =>
  r<MonitorCheck[]>(`${P}/monitors/${id}/checks?limit=20`);

export const listGoals = (r: AuthenticatedRequest) => r<ProactiveGoal[]>(`${P}/goals?limit=100`);
export const createGoal = (r: AuthenticatedRequest, body: {
  title: string; description?: string; run_prompt?: string | null; importance: number;
  deadline_at?: string | null; interval_minutes?: number | null;
}) => r<ProactiveGoal>(`${P}/goals`, { method: 'POST', json: body });
export const updateGoal = (r: AuthenticatedRequest, id: number, body: { progress?: number; note?: string }) =>
  r<ProactiveGoal>(`${P}/goals/${id}`, { method: 'PATCH', json: body });
export const goalAction = (r: AuthenticatedRequest, id: number, action: 'pause' | 'resume' | 'cancel') =>
  r<ProactiveGoal>(`${P}/goals/${id}/${action}`, { method: 'POST' });
export const listPriorities = (r: AuthenticatedRequest) => r<PriorityItem[]>(`${P}/priorities`);

export const getPreferences = (r: AuthenticatedRequest) => r<NotificationPreferences>(`${P}/notification-preferences`);
export const putPreferences = (r: AuthenticatedRequest, body: NotificationPreferences) => {
  // Send only writable fields; the address is managed by its own endpoints.
  const writable = { ...body };
  delete writable.email_address;
  delete writable.email_verified;
  delete writable.email_available;
  return r<NotificationPreferences>(`${P}/notification-preferences`, { method: 'PUT', json: writable });
};
export const startEmailVerification = (r: AuthenticatedRequest, address: string) =>
  r<NotificationPreferences>(`${P}/notification-preferences/email`, { method: 'POST', json: { address } });
export const verifyEmail = (r: AuthenticatedRequest, code: string) =>
  r<NotificationPreferences>(`${P}/notification-preferences/email/verify`, { method: 'POST', json: { code } });
export const removeEmail = (r: AuthenticatedRequest) =>
  r<NotificationPreferences>(`${P}/notification-preferences/email`, { method: 'DELETE' });
