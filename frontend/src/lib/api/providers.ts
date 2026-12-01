import type { AuthenticatedRequest } from '@/lib/api/catalog';

export type CircuitState = 'closed' | 'half_open' | 'open' | string;

export interface ProviderStatus {
  provider_id: string;
  display_name: string;
  configured: boolean;
  circuit_state: CircuitState;
  consecutive_failures: number;
  available: boolean;
  model_count: number;
}

export interface ProviderModelStatus {
  model_id: string;
  display_name: string;
  provider: string;
  tiers: string[];
  is_default: boolean;
  input_per_token_usd: string | null;
  output_per_token_usd: string | null;
  fallbacks: string[];
  circuit_state: CircuitState;
  available: boolean;
  calls: number;
  failure_rate: number;
  latency_ms: number | null;
  last_error: string | null;
}

export interface ModelPreferences {
  default_model: string | null;
  /** null = platform fallback chain; [] = no fallback. */
  fallback_models: string[] | null;
  effective_default_model: string | null;
  effective_fallback_models: string[] | null;
  withdrawn_models: string[];
}

export interface ProviderOverview {
  providers: ProviderStatus[];
  models: ProviderModelStatus[];
  platform_default_model: string;
  platform_fallbacks: string[];
  preferences: ModelPreferences;
}

export const getProviderOverview = (r: AuthenticatedRequest): Promise<ProviderOverview> =>
  r<ProviderOverview>('/api/v1/providers', { method: 'GET' });

export const updateModelPreferences = (
  r: AuthenticatedRequest,
  body: { default_model: string | null; fallback_models: string[] | null },
): Promise<ModelPreferences> =>
  r<ModelPreferences>('/api/v1/providers/preferences', { method: 'PUT', json: body });
