import type { MeterLine, Plan } from '@/lib/api/billing';

export const money = (cents: number, currency = 'USD'): string =>
  new Intl.NumberFormat('en-US', { style: 'currency', currency }).format(cents / 100);

export function planPrice(plan: Plan, interval: 'month' | 'year'): string {
  const cents = interval === 'year' ? plan.price_cents_year : plan.price_cents_month;
  if (cents <= 0) return plan.key === 'free' ? 'Free' : 'Custom';
  const per = plan.scope === 'organization' ? `per seat / ${interval}` : `/ ${interval}`;
  return `${money(cents, plan.currency)} ${per}`;
}

/** A limit of null/0 means "no cap" (platform default or unlimited plan). */
export const hasCap = (line: MeterLine): boolean => line.limit !== null && Number(line.limit) > 0;

export function formatMeter(line: MeterLine, value: string | number): string {
  const n = Number(value);
  if (line.unit === 'bytes') {
    if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
    if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`;
    return `${Math.round(n / 1024)} KB`;
  }
  if (line.unit === 'USD') return `$${n.toFixed(2)}`;
  if (line.unit === 'seconds') return n >= 3600 ? `${(n / 3600).toFixed(1)} h` : `${Math.round(n / 60)} min`;
  return n.toLocaleString('en-US');
}

export const LIMIT_LABELS: Record<string, string> = {
  monthly_tokens: 'Monthly tokens', monthly_cost_usd: 'Monthly model cost (USD)', daily_messages: 'Daily messages',
  monthly_agent_runs: 'Monthly agent runs', monthly_sandbox_seconds: 'Monthly sandbox seconds',
  storage_bytes: 'Storage (bytes)', monthly_api_requests: 'Monthly API requests',
};
export const FEATURE_LABELS: Record<string, string> = {
  priority_support: 'Priority support', audit_export: 'Organization audit access', sso: 'Single sign-on',
};
