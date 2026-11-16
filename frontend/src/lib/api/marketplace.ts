import type { AuthenticatedRequest } from '@/lib/api/client';

type Req = AuthenticatedRequest;
const get = <T,>(r: Req, path: string) => r<T>(path, { method: 'GET' });
const send = <T,>(r: Req, method: string, path: string, json?: unknown) =>
  r<T>(path, json === undefined ? { method } : { method, json });

export type ListingKind = 'agent' | 'tool' | 'workflow_template' | 'integration';

export interface PublisherBrief { slug: string; display_name: string; verified: boolean }
export interface Listing {
  id: number; slug: string; kind: ListingKind; name: string; summary: string; description: string;
  category: string; tags: string[]; pricing_model: 'free' | 'paid'; price_cents: number; currency: string;
  publisher: PublisherBrief; version: string | null; capabilities: string[]; risk_level: 'low' | 'high' | null;
  compatible: boolean; install_count: number; rating_average: number | null; rating_count: number; installed: boolean;
}
export interface ListingDetail extends Listing { content: Record<string, unknown> | null; changelog: string; versions: string[] }
export interface Install {
  id: number; listing_id: number; listing_slug: string; listing_name: string; kind: ListingKind;
  status: 'enabled' | 'disabled' | 'suspended'; installed_version: string; published_version: string | null;
  update_available: boolean; granted_capabilities: string[]; config: Record<string, unknown>;
  custom_agent_ref: string | null; workflow_id: number | null; health_status: string | null;
  health_checked_at: string | null; health_detail: string | null; created_at: string;
}
export interface ListingFilters { q?: string; kind?: ListingKind | ''; category?: string; verified_only?: boolean; sort?: 'popular' | 'rating' | 'newest' }

export const searchListings = (r: Req, f: ListingFilters = {}) => {
  const p = new URLSearchParams();
  if (f.q) p.set('q', f.q);
  if (f.kind) p.set('kind', f.kind);
  if (f.category) p.set('category', f.category);
  if (f.verified_only) p.set('verified_only', 'true');
  p.set('sort', f.sort ?? 'popular');
  return get<Listing[]>(r, `/api/v1/marketplace/listings?${p.toString()}`);
};
export const getListing = (r: Req, id: number) => get<ListingDetail>(r, `/api/v1/marketplace/listings/${id}`);
export const listCategories = (r: Req) => get<Array<{ category: string; count: number }>>(r, '/api/v1/marketplace/categories');
export const installListing = (r: Req, id: number, accept_capabilities: string[]) =>
  send<Install>(r, 'POST', `/api/v1/marketplace/listings/${id}/install`, { accept_capabilities, config: {} });
export const listInstalls = (r: Req) => get<Install[]>(r, '/api/v1/marketplace/installs');
export const setInstallEnabled = (r: Req, id: number, enabled: boolean) =>
  send<Install>(r, 'PATCH', `/api/v1/marketplace/installs/${id}`, { enabled });
export const updateInstall = (r: Req, id: number, accept_capabilities: string[]) =>
  send<Install>(r, 'POST', `/api/v1/marketplace/installs/${id}/update`, { accept_capabilities });
export const uninstallListing = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/marketplace/installs/${id}`);
export const reviewListing = (r: Req, id: number, rating: number, body: string) =>
  send<unknown>(r, 'PUT', `/api/v1/marketplace/listings/${id}/review`, { rating, body });

// --- integrations (credentials are write-only) -----------------------------
export interface Connection {
  install_id: number; auth_type: string; connected: boolean; hint: string | null; expires_at: string | null;
  health_status: string | null; health_checked_at: string | null; health_detail: string | null;
}
export const getConnection = (r: Req, id: number) => get<Connection>(r, `/api/v1/integrations/${id}`);
export const setApiKey = (r: Req, id: number, api_key: string) =>
  send<Connection>(r, 'PUT', `/api/v1/integrations/${id}/credentials`, { api_key });
export const checkHealth = (r: Req, id: number) => send<Connection>(r, 'POST', `/api/v1/integrations/${id}/health`);

// --- publisher ---------------------------------------------------------------
export interface Publisher { id: number; slug: string; display_name: string; website: string | null; verified: boolean; suspended: boolean; created_at: string }
export interface OwnListing {
  id: number; slug: string; kind: ListingKind; name: string; summary: string; description: string; category: string;
  tags: string[]; pricing_model: 'free' | 'paid'; price_cents: number; currency: string;
  status: 'draft' | 'published' | 'suspended' | 'removed'; published_version_id: number | null;
  install_count: number; rating_average: number | null; rating_count: number; created_at: string; updated_at: string;
}
export interface VersionInfo {
  id: number; listing_id: number; version: string; status: 'draft' | 'in_review' | 'approved' | 'rejected' | 'yanked';
  changelog: string; capabilities: string[]; risk_level: 'low' | 'high'; min_platform_version: string;
  review_note: string | null; submitted_at: string | null; created_at: string;
}
export interface ListingAnalytics {
  listing_id: number; name: string; status: string; active_installs: number; total_installs: number;
  rating_average: number | null; rating_count: number; usage_30d: Record<string, number>;
}
export interface PublisherAnalytics { listings: ListingAnalytics[]; daily_usage_30d: Array<{ day: string; units: number }> }
export interface ListingInput {
  kind: ListingKind; slug: string; name: string; summary: string; description?: string; category: string;
  tags?: string[]; pricing_model?: 'free' | 'paid'; price_cents?: number;
}
export interface VersionInput { version: string; changelog?: string; capabilities: string[]; content: Record<string, unknown> }

export const getPublisher = (r: Req) => get<Publisher>(r, '/api/v1/publisher/me');
export const registerPublisher = (r: Req, slug: string, display_name: string) =>
  send<Publisher>(r, 'POST', '/api/v1/publisher', { slug, display_name });
export const listOwnListings = (r: Req) => get<OwnListing[]>(r, '/api/v1/publisher/listings');
export const createListing = (r: Req, input: ListingInput) => send<OwnListing>(r, 'POST', '/api/v1/publisher/listings', input);
export const listVersions = (r: Req, id: number) => get<VersionInfo[]>(r, `/api/v1/publisher/listings/${id}/versions`);
export const createVersion = (r: Req, id: number, input: VersionInput) =>
  send<VersionInfo>(r, 'POST', `/api/v1/publisher/listings/${id}/versions`, input);
export const submitVersion = (r: Req, id: number, versionId: number) =>
  send<VersionInfo>(r, 'POST', `/api/v1/publisher/listings/${id}/versions/${versionId}/submit`);
export const rollbackListing = (r: Req, id: number, version_id: number) =>
  send<OwnListing>(r, 'POST', `/api/v1/publisher/listings/${id}/rollback`, { version_id });
export const yankVersion = (r: Req, id: number, versionId: number, note: string) =>
  send<VersionInfo>(r, 'POST', `/api/v1/publisher/listings/${id}/versions/${versionId}/yank`, { note });
export const getPublisherAnalytics = (r: Req) => get<PublisherAnalytics>(r, '/api/v1/publisher/analytics');
export const listingHistory = (r: Req, id: number) =>
  get<Array<{ id: number; action: string; note: string | null; created_at: string }>>(r, `/api/v1/publisher/listings/${id}/history`);

// --- moderation (admin) ---------------------------------------------------------
export interface QueueItem { version: VersionInfo & { content: Record<string, unknown> }; listing: OwnListing; publisher: PublisherBrief }
export const moderationQueue = (r: Req) => get<QueueItem[]>(r, '/api/v1/admin/marketplace/queue');
export const reviewVersion = (r: Req, versionId: number, approve: boolean, note: string) =>
  send<VersionInfo>(r, 'POST', `/api/v1/admin/marketplace/versions/${versionId}/review`, { approve, note: note || null });
export const moderateListing = (r: Req, id: number, action: 'suspend' | 'restore' | 'remove', note: string) =>
  send<OwnListing>(r, 'POST', `/api/v1/admin/marketplace/listings/${id}/${action}`, { note });
