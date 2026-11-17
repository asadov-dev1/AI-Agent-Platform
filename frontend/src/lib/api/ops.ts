import type { AuthenticatedRequest } from '@/lib/api/client';

/** Each collector section is either its data or {error}; never assume healthy. */
export type Section = Record<string, unknown> & { error?: string };

export interface OpsSummary {
  generated_at: string;
  release: { version: string; commit: string; environment: string };
  database: Section;
  database_pool: Section;
  redis: Section;
  queues: Section & { depths?: Record<string, number>; total?: number };
  workers: Section & {
    count?: number;
    processes?: Array<{ host: string | null; queues: string[]; release: string | null; uptime_seconds: number }>;
  };
  executions: Section;
  outbox: Section;
  jobs: Section;
  sandbox: Section;
  browser: Section;
  billing: Section;
  resources: Section;
  backup: { configured: boolean; last_success_age_seconds?: number; verified?: boolean; encrypted?: boolean;
    artifacts?: number; error?: string };
  circuits: Array<Record<string, unknown> & { name?: string; state?: string }>;
  alerts_firing: { info: number; warn: number; page: number };
}

export type AlertSeverity = 'info' | 'warn' | 'page';

export interface OpsAlert {
  id: number;
  rule: string;
  severity: AlertSeverity;
  status: 'firing' | 'resolved';
  value: string | null;
  threshold: string | null;
  summary: string;
  first_fired_at: string;
  last_seen_at: string;
  resolved_at: string | null;
  acknowledged_at: string | null;
}

export interface AlertRule {
  key: string;
  title: string;
  description: string;
  category: string;
  unit: string;
  enabled: boolean;
  threshold: string;
  default_threshold: string;
  severity: AlertSeverity;
  cooldown_seconds: number;
  overridden: boolean;
}

const O = '/api/v1/admin/ops';
export const getOpsSummary = (r: AuthenticatedRequest) => r<OpsSummary>(`${O}/summary`);
export const listOpsAlerts = (r: AuthenticatedRequest, status?: 'firing' | 'resolved') =>
  r<OpsAlert[]>(`${O}/alerts?limit=50${status ? `&status=${status}` : ''}`);
export const acknowledgeAlert = (r: AuthenticatedRequest, id: number) =>
  r<OpsAlert>(`${O}/alerts/${id}/acknowledge`, { method: 'POST' });
export const evaluateAlerts = (r: AuthenticatedRequest) => r<Record<string, unknown>>(`${O}/alerts/evaluate`, { method: 'POST' });
export const listAlertRules = (r: AuthenticatedRequest) => r<AlertRule[]>(`${O}/alert-rules`);
export const updateAlertRule = (r: AuthenticatedRequest, key: string, body: {
  enabled?: boolean; threshold?: string; severity?: AlertSeverity; reset?: boolean;
}) => r<AlertRule>(`${O}/alert-rules/${encodeURIComponent(key)}`, { method: 'PUT', json: body });
