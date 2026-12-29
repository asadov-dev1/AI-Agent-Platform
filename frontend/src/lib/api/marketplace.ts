import type { AuthenticatedRequest } from '@/lib/api/client';

type Req = AuthenticatedRequest;
const get = <T,>(r: Req, path: string) => r<T>(path, { method: 'GET' });
const send = <T,>(r: Req, method: string, path: string, json?: unknown) =>
  r<T>(path, json === undefined ? { method } : { method, json });

export type ListingKind = 'agent' | 'tool' | 'workflow_template' | 'integration';
export type Visibility = 'public' | 'unlisted' | 'private';
/** paid = one-time purchase; subscription = recurring. */
export type PricingModel = 'free' | 'paid' | 'subscription';

export interface PublisherBrief { slug: string; display_name: string; verified: boolean }
export interface Listing {
  id: number; slug: string; kind: ListingKind; name: string; summary: string; description: string;
  category: string; tags: string[]; pricing_model: PricingModel; price_cents: number; currency: string;
  billing_interval: 'month' | 'year' | null; trial_days: number;
  publisher: PublisherBrief; version: string | null; capabilities: string[]; risk_level: 'low' | 'high' | null;
  compatible: boolean; install_count: number; rating_average: number | null; rating_count: number; installed: boolean;
  visibility: Visibility; entitled: boolean;
}
export interface ListingDetail extends Listing {
  content: Record<string, unknown> | null; changelog: string; versions: string[]; run_count_30d: number;
  created_at: string | null; updated_at: string | null;
}
export interface ConfigField {
  key: string; label: string; type: 'string' | 'number' | 'boolean' | 'enum'; description?: string;
  required?: boolean; default?: string | number | boolean | null; options?: string[];
}
export type ConfigValues = Record<string, string | number | boolean>;
export interface PublisherProfile {
  slug: string; display_name: string; website: string | null; bio: string | null; verified: boolean; created_at: string;
  listing_count: number; total_installs: number; rating_average: number | null; rating_count: number; listings: Listing[];
}
export interface Review { id: number; listing_id: number; rating: number; body: string; reviewer: string; created_at: string; updated_at: string; own: boolean }
export interface Install {
  id: number; listing_id: number; listing_slug: string; listing_name: string; kind: ListingKind;
  status: 'enabled' | 'disabled' | 'suspended'; installed_version: string; published_version: string | null;
  update_available: boolean; available_versions: string[]; config_schema: ConfigField[]; granted_capabilities: string[]; config: Record<string, unknown>;
  custom_agent_ref: string | null; workflow_id: number | null; health_status: string | null;
  health_checked_at: string | null; health_detail: string | null; created_at: string;
}
export interface ListingFilters {
  q?: string; kind?: ListingKind | ''; category?: string; verified_only?: boolean; pricing?: PricingModel | '';
  min_rating?: number; sort?: 'popular' | 'rating' | 'newest';
}

export const searchListings = (r: Req, f: ListingFilters = {}) => {
  const p = new URLSearchParams();
  if (f.q) p.set('q', f.q);
  if (f.kind) p.set('kind', f.kind);
  if (f.category) p.set('category', f.category);
  if (f.verified_only) p.set('verified_only', 'true');
  if (f.pricing) p.set('pricing', f.pricing);
  if (f.min_rating) p.set('min_rating', String(f.min_rating));
  p.set('sort', f.sort ?? 'popular');
  return get<Listing[]>(r, `/api/v1/marketplace/listings?${p.toString()}`);
};
export const getListing = (r: Req, id: number) => get<ListingDetail>(r, `/api/v1/marketplace/listings/${id}`);
export const listCategories = (r: Req) => get<Array<{ category: string; count: number }>>(r, '/api/v1/marketplace/categories');
export const getListingBySlug = (r: Req, slug: string) =>
  get<ListingDetail>(r, `/api/v1/marketplace/listings/by-slug/${encodeURIComponent(slug)}`);
export const getPublisherProfile = (r: Req, slug: string) =>
  get<PublisherProfile>(r, `/api/v1/marketplace/publishers/${encodeURIComponent(slug)}`);
export const installListing = (r: Req, id: number, accept_capabilities: string[], config: ConfigValues = {}) =>
  send<Install>(r, 'POST', `/api/v1/marketplace/listings/${id}/install`, { accept_capabilities, config });
export const setInstallConfig = (r: Req, id: number, config: ConfigValues) =>
  send<Install>(r, 'PATCH', `/api/v1/marketplace/installs/${id}`, { config });
export const changeInstallVersion = (r: Req, id: number, accept_capabilities: string[], version?: string, config?: ConfigValues) =>
  send<Install>(r, 'POST', `/api/v1/marketplace/installs/${id}/update`, { accept_capabilities, version, config });
export const listReviews = (r: Req, id: number) => get<Review[]>(r, `/api/v1/marketplace/listings/${id}/reviews`);
export const deleteOwnReview = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/marketplace/listings/${id}/review`);
export const reportReview = (r: Req, id: number, reviewId: number, reason: string) =>
  send<void>(r, 'POST', `/api/v1/marketplace/listings/${id}/reviews/${reviewId}/report`, { reason });
export const listInstalls = (r: Req) => get<Install[]>(r, '/api/v1/marketplace/installs');
export const setInstallEnabled = (r: Req, id: number, enabled: boolean) =>
  send<Install>(r, 'PATCH', `/api/v1/marketplace/installs/${id}`, { enabled });
export const updateInstall = (r: Req, id: number, accept_capabilities: string[]) =>
  send<Install>(r, 'POST', `/api/v1/marketplace/installs/${id}/update`, { accept_capabilities });
export const uninstallListing = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/marketplace/installs/${id}`);
export const reviewListing = (r: Req, id: number, rating: number, body: string) =>
  send<unknown>(r, 'PUT', `/api/v1/marketplace/listings/${id}/review`, { rating, body });

export interface ToolInvokeResponse { sandbox_id: number; status: string }
export const invokeInstall = (r: Req, installId: number, projectId: number, input: Record<string, unknown>) =>
  send<ToolInvokeResponse>(r, 'POST', `/api/v1/marketplace/installs/${installId}/invoke`, { project_id: projectId, input });

// --- integrations (credentials are write-only) -----------------------------
export interface Connection {
  install_id: number; auth_type: string; connected: boolean; hint: string | null; expires_at: string | null;
  health_status: string | null; health_checked_at: string | null; health_detail: string | null;
}
export const getConnection = (r: Req, id: number) => get<Connection>(r, `/api/v1/integrations/${id}`);
export const setApiKey = (r: Req, id: number, api_key: string) =>
  send<Connection>(r, 'PUT', `/api/v1/integrations/${id}/credentials`, { api_key });
export const deleteCredentials = (r: Req, id: number) =>
  send<void>(r, 'DELETE', `/api/v1/integrations/${id}/credentials`);
export const setOAuth2Credentials = (r: Req, id: number, client_id: string, client_secret: string) =>
  send<Connection>(r, 'PUT', `/api/v1/integrations/${id}/credentials`, { client_id, client_secret });
export interface OAuthStartResponse { authorize_url: string }
export const oauthStart = (r: Req, id: number, redirect_uri: string) =>
  send<OAuthStartResponse>(r, 'POST', `/api/v1/integrations/${id}/oauth/start`, { redirect_uri });
export const oauthCallback = (r: Req, id: number, code: string, state: string, redirect_uri: string) =>
  send<Connection>(r, 'POST', `/api/v1/integrations/${id}/oauth/callback`, { code, state, redirect_uri });
export const checkHealth = (r: Req, id: number) => send<Connection>(r, 'POST', `/api/v1/integrations/${id}/health`);

// --- publisher ---------------------------------------------------------------
export interface Publisher { id: number; slug: string; display_name: string; website: string | null; bio: string | null; verified: boolean; suspended: boolean; created_at: string }
export interface OwnListing {
  id: number; slug: string; kind: ListingKind; name: string; summary: string; description: string; category: string;
  tags: string[]; pricing_model: PricingModel; price_cents: number; currency: string;
  billing_interval: 'month' | 'year' | null; trial_days: number;
  status: 'draft' | 'published' | 'suspended' | 'removed'; visibility: Visibility; published_version_id: number | null;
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
  tags?: string[]; pricing_model?: PricingModel; price_cents?: number; currency?: string;
  billing_interval?: 'month' | 'year'; trial_days?: number; visibility?: Visibility;
}
export interface VersionInput { version: string; changelog?: string; capabilities: string[]; content: Record<string, unknown> }

export const getPublisher = (r: Req) => get<Publisher>(r, '/api/v1/publisher/me');
export const registerPublisher = (r: Req, slug: string, display_name: string) =>
  send<Publisher>(r, 'POST', '/api/v1/publisher', { slug, display_name });
export const updatePublisher = (r: Req, changes: { display_name?: string; website?: string; bio?: string }) =>
  send<Publisher>(r, 'PATCH', '/api/v1/publisher/me', changes);
export const updateListing = (r: Req, id: number, changes: Partial<ListingInput> & { description?: string }) =>
  send<OwnListing>(r, 'PATCH', `/api/v1/publisher/listings/${id}`, changes);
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
export const listingModerationHistory = (r: Req, id: number) =>
  get<Array<{ id: number; action: string; note: string | null; created_at: string }>>(r, `/api/v1/admin/marketplace/listings/${id}/history`);

export const listPublishers = (r: Req) => get<Publisher[]>(r, '/api/v1/admin/marketplace/publishers');
export const suspendPublisher = (r: Req, id: number, note: string) =>
  send<Publisher>(r, 'POST', `/api/v1/admin/marketplace/publishers/${id}/suspend`, { note });
export const restorePublisher = (r: Req, id: number, note: string) =>
  send<Publisher>(r, 'POST', `/api/v1/admin/marketplace/publishers/${id}/restore`, { note });
export const verifyPublisher = (r: Req, id: number, note: string) =>
  send<Publisher>(r, 'POST', `/api/v1/admin/marketplace/publishers/${id}/verify`, { note });
export const unverifyPublisher = (r: Req, id: number, note: string) =>
  send<Publisher>(r, 'POST', `/api/v1/admin/marketplace/publishers/${id}/unverify`, { note });

export interface ReportedReview extends Review { hidden: boolean; report_count: number; reasons: string[] }
export const reportedReviews = (r: Req) => get<ReportedReview[]>(r, '/api/v1/admin/marketplace/reviews/reported');
export const restoreReview = (r: Req, id: number) => send<void>(r, 'POST', `/api/v1/admin/marketplace/reviews/${id}/restore`);
export const removeReview = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/admin/marketplace/reviews/${id}`);
