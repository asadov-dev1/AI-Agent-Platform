import type { AuthenticatedRequest } from '@/lib/api/client';

export interface ScopeInfo { scope: string; description: string }

export interface ApiKey {
  id: number;
  name: string;
  key_prefix: string;
  scopes: string[];
  rate_limit_per_minute: number;
  expires_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  rotated_from_id: number | null;
  created_at: string;
  status: 'active' | 'expired' | 'revoked';
}
/** `key` is the plaintext secret: returned exactly once. */
export interface ApiKeyCreated extends ApiKey { key: string }
export interface ApiKeyRotated { new_key: ApiKeyCreated; old_key: ApiKey }
export interface KeyUsageDay { date: string; requests: number; denied: number; rate_limited: number }

export interface Webhook {
  id: number;
  url: string;
  description: string;
  event_types: string[];
  is_active: boolean;
  disabled_reason: string | null;
  consecutive_failures: number;
  secret_hint: string;
  created_at: string;
}
/** `secret` is the signing secret: returned exactly once. */
export interface WebhookCreated extends Webhook { secret: string }
export interface WebhookEvent { type: string; description: string }
export interface WebhookDelivery {
  id: number;
  endpoint_id: number;
  event_id: string;
  event_type: string;
  status: 'pending' | 'succeeded' | 'failed';
  attempts: number;
  next_attempt_at: string;
  last_status_code: number | null;
  last_error: string | null;
  last_duration_ms: number | null;
  delivered_at: string | null;
  created_at: string;
}

export interface OpenApiOperation { summary?: string; description?: string; 'x-required-scope': string | null }
export interface OpenApiDocument {
  info: { title: string; version: string; description: string };
  paths: Record<string, Record<string, OpenApiOperation>>;
}

type Req = AuthenticatedRequest;

export const listScopes = (r: Req) => r<ScopeInfo[]>('/api/v1/developer/scopes');
export const listKeys = (r: Req) => r<ApiKey[]>('/api/v1/developer/keys');
export const createKey = (r: Req, body: { name: string; scopes: string[]; expires_in_days?: number; rate_limit_per_minute?: number }) =>
  r<ApiKeyCreated>('/api/v1/developer/keys', { method: 'POST', json: body });
export const rotateKey = (r: Req, id: number, graceHours?: number) =>
  r<ApiKeyRotated>(`/api/v1/developer/keys/${id}/rotate`, {
    method: 'POST', json: graceHours === undefined ? {} : { grace_hours: graceHours },
  });
export const revokeKey = (r: Req, id: number) => r<void>(`/api/v1/developer/keys/${id}`, { method: 'DELETE' });
export const getKeyUsage = (r: Req, id: number) =>
  r<{ key_id: number; days: KeyUsageDay[]; ephemeral: boolean }>(`/api/v1/developer/keys/${id}/usage`);

export const listWebhookEvents = (r: Req) => r<WebhookEvent[]>('/api/v1/developer/webhook-events');
export const listWebhooks = (r: Req) => r<Webhook[]>('/api/v1/developer/webhooks');
export const createWebhook = (r: Req, body: { url: string; event_types: string[]; description?: string }) =>
  r<WebhookCreated>('/api/v1/developer/webhooks', { method: 'POST', json: body });
export const updateWebhook = (r: Req, id: number, body: Partial<{ url: string; event_types: string[]; description: string; is_active: boolean }>) =>
  r<Webhook>(`/api/v1/developer/webhooks/${id}`, { method: 'PATCH', json: body });
export const rotateWebhookSecret = (r: Req, id: number) =>
  r<WebhookCreated>(`/api/v1/developer/webhooks/${id}/rotate-secret`, { method: 'POST' });
export const deleteWebhook = (r: Req, id: number) => r<void>(`/api/v1/developer/webhooks/${id}`, { method: 'DELETE' });
export const testWebhook = (r: Req, id: number) =>
  r<WebhookDelivery>(`/api/v1/developer/webhooks/${id}/test`, { method: 'POST' });
export const listDeliveries = (r: Req, id: number, status?: string) =>
  r<WebhookDelivery[]>(`/api/v1/developer/webhooks/${id}/deliveries?limit=50${status ? `&status=${status}` : ''}`);
export const redeliver = (r: Req, id: number, deliveryId: number) =>
  r<WebhookDelivery>(`/api/v1/developer/webhooks/${id}/deliveries/${deliveryId}/redeliver`, { method: 'POST' });

export const getPublicOpenApi = (r: Req) => r<OpenApiDocument>('/api/v1/developer/openapi.json');

export interface UsageSummary { total_messages: number; total_tokens: number; total_cost_usd: string }
export const getUsageSummary = (r: Req) => r<UsageSummary>('/api/v1/usage/summary');
