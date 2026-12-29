import { buildApiUrl, type AuthenticatedRequest } from '@/lib/api/client';

type Req = AuthenticatedRequest;
const get = <T,>(r: Req, path: string) => r<T>(path, { method: 'GET' });
const post = <T,>(r: Req, path: string, json?: unknown, headers?: Record<string, string>) =>
  r<T>(path, { method: 'POST', ...(json === undefined ? {} : { json }), ...(headers ? { headers } : {}) });

export type Interval = 'month' | 'year';

export interface Plan {
  id: number; key: string; name: string; description: string; scope: 'individual' | 'organization';
  price_cents_month: number; price_cents_year: number; currency: string; min_seats: number; max_seats: number | null;
  trial_days: number; self_serve: boolean; limits: Record<string, number>; features: Record<string, boolean>;
  purchasable: boolean; is_active?: boolean; provider_price_ids?: Record<string, string>;
}
export interface Subscription {
  id: number; plan_key: string; status: string; interval: Interval; seats: number; provider: string;
  current_period_start: string | null; current_period_end: string | null; trial_end: string | null;
  cancel_at_period_end: boolean; canceled_at: string | null;
  pending_plan_key: string | null; pending_interval: Interval | null; pending_seats: number | null;
}
export interface MeterLine {
  meter: string; label: string; used: string | number; limit: string | number | null; unit: string;
  window: 'month' | 'day' | 'current'; exceeded: boolean;
}
export interface BillingOverview {
  plan: Plan | null; source: 'subscription' | 'free' | 'unbilled'; subscription: Subscription | null;
  seats_in_use: number | null; billing_owner_user_id: number | null; billing_email: string | null;
  provider: 'disabled' | 'test' | 'stripe'; usage: MeterLine[];
}
export interface Invoice {
  id: number; number: string | null; status: string; currency: string; subtotal_cents: number; tax_cents: number;
  total_cents: number; amount_paid_cents: number; amount_refunded_cents: number; period_start: string | null;
  period_end: string | null; hosted_invoice_url: string | null; issued_at: string | null; paid_at: string | null; created_at: string;
}
export interface Payment {
  id: number; invoice_id: number | null; amount_cents: number; amount_refunded_cents: number; currency: string;
  status: string; failure_code: string | null; created_at: string;
}
export interface RevenueSummary {
  currency: string; gross_cents: number; fee_cents: number; net_accrued_cents: number; reversed_cents: number;
  entries: number; payouts_enabled: boolean;
}

/** Individual billing lives at /api/v1/billing, organization billing under the organization. */
export const billingBase = (orgId?: number): string => (orgId ? `/api/v1/organizations/${orgId}/billing` : '/api/v1/billing');

export const listPlans = (r: Req) => get<Plan[]>(r, '/api/v1/billing/plans');
export const getBilling = (r: Req, orgId?: number) => get<BillingOverview>(r, billingBase(orgId) === '/api/v1/billing' ? '/api/v1/billing/overview' : billingBase(orgId));
export const startCheckout = (r: Req, body: { plan_key: string; interval: Interval; seats?: number }, orgId?: number) =>
  post<{ checkout_id: number; url: string; provider: string }>(r, `${billingBase(orgId)}/checkout`, body);
export const changePlan = (r: Req, body: { plan_key: string; interval: Interval; seats?: number }, orgId?: number) =>
  post<BillingOverview>(r, `${billingBase(orgId)}/subscription/change`, body);
export const cancelSubscription = (r: Req, immediately: boolean, orgId?: number) =>
  post<BillingOverview>(r, `${billingBase(orgId)}/subscription/cancel`, { immediately });
export const resumeSubscription = (r: Req, orgId?: number) => post<BillingOverview>(r, `${billingBase(orgId)}/subscription/resume`);
export const openPortal = (r: Req, orgId?: number) => post<{ url: string }>(r, `${billingBase(orgId)}/portal`);
export const listInvoices = (r: Req, orgId?: number) => get<Invoice[]>(r, `${billingBase(orgId)}/invoices?limit=50`);
export const listPayments = (r: Req, orgId?: number) => get<Payment[]>(r, `${billingBase(orgId)}/payments?limit=50`);
export const completeTestCheckout = (r: Req, sessionId: string) => post<{ events: string[] }>(r, '/api/v1/billing/test/complete', { session_id: sessionId });
export const buyListing = (r: Req, listingId: number) => post<{ checkout_id: number; url: string }>(r, `/api/v1/billing/marketplace/${listingId}/checkout`);
export interface MarketplacePurchase {
  id: number; listing_id: number; listing_slug: string; listing_name: string; status: string; amount_cents: number;
  currency: string; amount_refunded_cents: number; created_at: string; completed_at: string | null;
}
export interface MarketplaceSubscription {
  id: number; listing_id: number; listing_slug: string; listing_name: string; status: string; interval: Interval;
  amount_cents: number; currency: string; trial_end: string | null; current_period_end: string | null;
  cancel_at_period_end: boolean; canceled_at: string | null; created_at: string;
}
export interface PublisherSale {
  id: number; listing_id: number; listing_name: string; kind: 'purchase' | 'subscription'; gross_cents: number;
  fee_cents: number; net_cents: number; fee_bps: number; currency: string; status: string; created_at: string; reversed_at: string | null;
}
export interface PublisherSubscribers {
  by_listing: Array<{ listing_id: number; listing_name: string; active: number; trialing: number; past_due: number; ended: number }>;
  subscriptions: MarketplaceSubscription[];
}
export interface CommissionSummary {
  currency: string; gross_cents: number; commission_cents: number; publisher_net_cents: number; reversed_gross_cents: number; entries: number;
}
const MP = '/api/v1/billing/marketplace';
export const listMarketplacePurchases = (r: Req) => get<MarketplacePurchase[]>(r, `${MP}/purchases?limit=100`);
export const listMarketplaceSubscriptions = (r: Req) => get<MarketplaceSubscription[]>(r, `${MP}/subscriptions`);
export const listMarketplaceSubscriptionInvoices = (r: Req, id: number) => get<Invoice[]>(r, `${MP}/subscriptions/${id}/invoices`);
export const cancelMarketplaceSubscription = (r: Req, id: number, immediately: boolean) =>
  post<MarketplaceSubscription>(r, `${MP}/subscriptions/${id}/cancel`, { immediately });
export const resumeMarketplaceSubscription = (r: Req, id: number) => post<MarketplaceSubscription>(r, `${MP}/subscriptions/${id}/resume`);
export const getPublisherSales = (r: Req) => get<PublisherSale[]>(r, '/api/v1/billing/publisher/sales?limit=100');
export const getPublisherSubscribers = (r: Req) => get<PublisherSubscribers>(r, '/api/v1/billing/publisher/subscriptions');
export const adminCommission = (r: Req) => get<CommissionSummary[]>(r, '/api/v1/admin/billing/marketplace/commission');

/** Downloads a one-time purchase receipt with the session token. */
export async function downloadPurchaseReceipt(token: string | null, purchaseId: number): Promise<void> {
  const response = await fetch(buildApiUrl(`${MP}/purchases/${purchaseId}/receipt`), {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!response.ok) throw new Error('The receipt could not be downloaded.');
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = `receipt-${purchaseId}.html`;
  anchor.click();
  URL.revokeObjectURL(url);
}
export const getPublisherRevenue = (r: Req) => get<RevenueSummary[]>(r, '/api/v1/billing/publisher/revenue');
export const setBillingOwner = (r: Req, orgId: number, userId: number) =>
  r<BillingOverview>(`${billingBase(orgId)}/owner`, { method: 'PUT', json: { user_id: userId } });

/** Downloads an invoice record. Fetched with the session token (a plain link cannot carry it). */
export async function downloadInvoice(token: string | null, invoiceId: number, format: 'html' | 'json', orgId?: number): Promise<void> {
  const response = await fetch(buildApiUrl(`${billingBase(orgId)}/invoices/${invoiceId}/download?format=${format}`), {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!response.ok) throw new Error('The invoice could not be downloaded.');
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = `invoice-${invoiceId}.${format}`;
  anchor.click();
  URL.revokeObjectURL(url);
}

// ----- administration -----------------------------------------------------------------
export interface AdminAccount {
  id: number; user_id: number | null; organization_id: number | null; billing_email: string | null; provider: string | null;
  plan_key: string | null; status: string | null; seats: number | null; current_period_end: string | null;
}
export interface BillingEventRow {
  id: number; provider: string; provider_event_id: string; event_type: string; status: string; attempts: number;
  last_error: string | null; received_at: string; processed_at: string | null;
}
export interface Adjustment {
  id: number; payment_id: number | null; kind: string; amount_cents: number; currency: string; reason: string;
  status: string; actor_user_id?: number | null; created_at: string;
}
export interface PlanUpdate {
  name?: string; description?: string; price_cents_month?: number; price_cents_year?: number; min_seats?: number;
  max_seats?: number; trial_days?: number; self_serve?: boolean; is_active?: boolean;
  limits?: Record<string, number>; features?: Record<string, boolean>; provider_price_ids?: Record<string, string>;
}
const A = '/api/v1/admin/billing';
export const adminPlans = (r: Req) => get<Plan[]>(r, `${A}/plans`);
export const adminUpdatePlan = (r: Req, id: number, body: PlanUpdate) => r<Plan>(`${A}/plans/${id}`, { method: 'PATCH', json: body });
export const adminAccounts = (r: Req) => get<AdminAccount[]>(r, `${A}/accounts?limit=100`);
export const adminPayments = (r: Req, accountId: number) => get<Payment[]>(r, `${A}/accounts/${accountId}/payments`);
export const adminAdjustments = (r: Req, accountId: number) => get<Adjustment[]>(r, `${A}/accounts/${accountId}/adjustments`);
export const adminCreateAdjustment = (
  r: Req,
  accountId: number,
  body: { kind: 'credit' | 'adjustment'; amount_cents: number; reason: string },
  key: string,
) => post<Adjustment>(r, `${A}/accounts/${accountId}/adjustments`, body, { 'Idempotency-Key': key });
export const adminGrant = (r: Req, body: { user_id?: number; organization_id?: number; plan_key: string; interval: Interval; seats?: number; period_end?: string; reason: string }) =>
  post<{ subscription_id: number }>(r, `${A}/subscriptions`, body);
export const adminCancel = (r: Req, accountId: number, reason: string, immediately: boolean) =>
  post<{ status: string }>(r, `${A}/accounts/${accountId}/cancel`, { reason, immediately });
export const adminReconcile = (r: Req, accountId: number) => post<{ status: string | null }>(r, `${A}/accounts/${accountId}/reconcile`);
export const adminRefund = (r: Req, paymentId: number, body: { amount_cents?: number; reason: string }, key: string) =>
  post<Adjustment>(r, `${A}/payments/${paymentId}/refund`, body, { 'Idempotency-Key': key });
export const adminEvents = (r: Req, status?: string) => get<BillingEventRow[]>(r, `${A}/events?limit=50${status ? `&status=${status}` : ''}`);
export const adminRequeue = (r: Req, id: number) => post<BillingEventRow>(r, `${A}/events/${id}/requeue`);
export const adminBillingAudit = (r: Req) => get<Array<{ id: number; actor_user_id: number | null; action: string; outcome: string; details: Record<string, unknown>; created_at: string }>>(r, `${A}/audit?limit=50`);
