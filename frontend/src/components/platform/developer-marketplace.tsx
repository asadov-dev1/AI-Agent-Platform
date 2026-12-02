'use client';

import { useEffect, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import {
  ConfigFields, initialConfig, ListingDetailView, price, PublisherProfileView, rating,
} from '@/components/platform/marketplace-detail';
import {
  changeInstallVersion, checkHealth, getConnection, getListing, getListingBySlug, listCategories, listInstalls,
  searchListings, setApiKey, setInstallConfig, setInstallEnabled, uninstallListing,
  type ConfigValues, type Install, type ListingDetail, type ListingFilters, type ListingKind,
} from '@/lib/api/marketplace';
import { useAction, useLoader } from '@/lib/use-loader';

const KINDS: Array<{ value: ListingKind | ''; label: string }> = [
  { value: '', label: 'All types' }, { value: 'agent', label: 'Agents' }, { value: 'tool', label: 'Tools' },
  { value: 'workflow_template', label: 'Workflow templates' }, { value: 'integration', label: 'Integrations' },
];

type View = { kind: 'browse' } | { kind: 'listing'; listing: ListingDetail } | { kind: 'publisher'; slug: string };

function IntegrationControls({ install }: { install: Install }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [key, setKey] = useState('');
  const conn = useLoader((r) => getConnection(r, install.id), [install.id]);
  const { busy, act } = useAction(setError);
  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? conn.error} />
      <p className="panel-muted">
        {conn.data?.connected ? `Connected (${conn.data.hint ?? 'no key'})` : 'Not connected'}
        {conn.data?.health_status ? ` · health: ${conn.data.health_status}${conn.data.health_detail ? ` (${conn.data.health_detail})` : ''}` : ''}
      </p>
      <form className="panel-row" onSubmit={(e: FormEvent) => {
        e.preventDefault();
        void act(async () => { await setApiKey(requestAuthenticated, install.id, key); setKey(''); await conn.reload(); });
      }}>
        <input type="password" autoComplete="off" aria-label="API key" placeholder="API key (stored encrypted, never shown again)" value={key} onChange={(e) => setKey(e.target.value)} />
        <button type="submit" className="button-secondary panel-button-sm" disabled={busy || key.length < 8}>Save key</button>
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !conn.data?.connected}
          onClick={() => { void act(async () => { await checkHealth(requestAuthenticated, install.id); await conn.reload(); }); }}>
          Check health
        </button>
      </form>
    </div>
  );
}

/** One installed item: enable/disable, settings, version pinning/update, uninstall. */
function InstallRow({ install: i, onChange }: { install: Install; onChange: () => Promise<void> }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [config, setConfig] = useState<ConfigValues>(() => initialConfig(i.config_schema, i.config));
  const [target, setTarget] = useState(i.published_version ?? i.installed_version);
  const { busy, act } = useAction(setError);

  const switchVersion = (version: string) => act(async () => {
    const live = await getListing(requestAuthenticated, i.listing_id);
    // The live listing only reports the live version's capabilities; for other versions the server
    // still enforces fresh consent when capabilities widen.
    const caps = version === live.version ? live.capabilities : i.granted_capabilities;
    const widened = caps.some((c) => !i.granted_capabilities.includes(c));
    if (widened && !window.confirm(`Version ${version} needs additional capabilities:\n${caps.join('\n')}\n\nGrant them?`)) return;
    await changeInstallVersion(requestAuthenticated, i.id, caps, version);
    await onChange();
  });

  return (
    <div className="panel-card">
      <ErrorNote message={error} />
      <strong>{i.listing_name}</strong> <Badge value={i.kind} /> <Badge value={i.status} /> · v{i.installed_version}
      {i.update_available ? <span> · v{i.published_version} available</span> : null}
      {i.kind === 'agent' && i.status === 'enabled' ? <p className="panel-muted">Available in chat, workflows and goal runs as “{i.listing_name}”.</p> : null}
      <div className="panel-row">
        {i.status !== 'suspended' ? (
          <button type="button" className="button-secondary panel-button-sm" disabled={busy}
            onClick={() => { void act(async () => { await setInstallEnabled(requestAuthenticated, i.id, i.status !== 'enabled'); await onChange(); }); }}>
            {i.status === 'enabled' ? 'Disable' : 'Enable'}
          </button>
        ) : <span className="panel-muted">Suspended by moderation — update to a newer version to restore.</span>}
        {i.update_available || i.status === 'suspended' ? (
          <button type="button" className="button-secondary panel-button-sm" disabled={busy || !i.published_version}
            onClick={() => { if (i.published_version) void switchVersion(i.published_version); }}>
            Update to v{i.published_version}
          </button>
        ) : null}
        {i.available_versions.length > 1 ? (
          <>
            <label htmlFor={`ver-${i.id}`} className="panel-muted">Version</label>
            <select id={`ver-${i.id}`} value={target} onChange={(e) => setTarget(e.target.value)}>
              {i.available_versions.map((v) => <option key={v} value={v}>v{v}{v === i.installed_version ? ' (installed)' : ''}</option>)}
            </select>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy || target === i.installed_version}
              onClick={() => { void switchVersion(target); }}>Switch</button>
          </>
        ) : null}
        <button type="button" className="button-quiet panel-button-sm" disabled={busy}
          onClick={() => { if (window.confirm(`Uninstall ${i.listing_name}?`)) void act(async () => { await uninstallListing(requestAuthenticated, i.id); await onChange(); }); }}>
          Uninstall
        </button>
      </div>
      {i.config_schema.length > 0 && i.status !== 'suspended' ? (
        <details>
          <summary>Settings</summary>
          <form className="panel-stack" onSubmit={(e: FormEvent) => {
            e.preventDefault();
            void act(async () => { await setInstallConfig(requestAuthenticated, i.id, config); await onChange(); });
          }}>
            <ConfigFields schema={i.config_schema} value={config} onChange={setConfig} />
            <button type="submit" className="button-primary panel-button-sm" disabled={busy}>Save settings</button>
          </form>
        </details>
      ) : null}
      {i.kind === 'integration' && i.status === 'enabled' ? <IntegrationControls install={i} /> : null}
    </div>
  );
}

export function DeveloperMarketplace(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [filters, setFilters] = useState<ListingFilters>({ q: '', kind: '', category: '', verified_only: false, pricing: '', sort: 'popular' });
  const [view, setView] = useState<View>({ kind: 'browse' });
  const { busy, act } = useAction(setError);
  const listings = useLoader((r) => searchListings(r, filters), [JSON.stringify(filters)]);
  const categories = useLoader((r) => listCategories(r));
  const installs = useLoader((r) => listInstalls(r));
  const set = (patch: Partial<ListingFilters>) => setFilters((f) => ({ ...f, ...patch }));

  const go = (next: View) => {
    setView(next);
    // Shareable URLs; read only in effects/handlers so server and client render the same markup.
    const qs = next.kind === 'listing' ? `?listing=${next.listing.slug}` : next.kind === 'publisher' ? `?publisher=${next.slug}` : '';
    window.history.replaceState(null, '', `/marketplace${qs}`);
  };
  const openListing = (fetcher: () => Promise<ListingDetail>) => act(async () => go({ kind: 'listing', listing: await fetcher() }));

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const slug = params.get('listing');
    const publisher = params.get('publisher');
    if (slug) void openListing(() => getListingBySlug(requestAuthenticated, slug));
    else if (publisher) void Promise.resolve().then(() => setView({ kind: 'publisher', slug: publisher }));
    // Only on first mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const refresh = async () => { await Promise.all([listings.reload(), installs.reload()]); };

  if (view.kind === 'listing') {
    return (
      <div className="panel-stack">
        <ErrorNote message={error} />
        <ListingDetailView listing={view.listing} onBack={() => go({ kind: 'browse' })}
          onPublisher={(slug) => go({ kind: 'publisher', slug })}
          onChange={() => { void refresh(); void openListing(() => getListingBySlug(requestAuthenticated, view.listing.slug)); }} />
      </div>
    );
  }
  if (view.kind === 'publisher') {
    return (
      <div className="panel-stack">
        <ErrorNote message={error} />
        <PublisherProfileView slug={view.slug} onBack={() => go({ kind: 'browse' })}
          onOpen={(l) => { void openListing(() => getListing(requestAuthenticated, l.id)); }} />
      </div>
    );
  }

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? listings.error ?? installs.error} />
      <Card title="Browse the marketplace">
        <div className="panel-row">
          <input type="search" aria-label="Search" placeholder="Search…" value={filters.q} onChange={(e) => set({ q: e.target.value })} />
          <select aria-label="Type" value={filters.kind} onChange={(e) => set({ kind: e.target.value as ListingKind | '' })}>
            {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
          </select>
          <select aria-label="Category" value={filters.category} onChange={(e) => set({ category: e.target.value })}>
            <option value="">All categories</option>
            {(categories.data ?? []).map((c) => <option key={c.category} value={c.category}>{c.category} ({c.count})</option>)}
          </select>
          <select aria-label="Price" value={filters.pricing} onChange={(e) => set({ pricing: e.target.value as 'free' | 'paid' | 'subscription' | '' })}>
            <option value="">Any price</option><option value="free">Free</option><option value="paid">One-time</option><option value="subscription">Subscription</option>
          </select>
          <select aria-label="Minimum rating" value={filters.min_rating ?? ''} onChange={(e) => set({ min_rating: e.target.value ? Number(e.target.value) : undefined })}>
            <option value="">Any rating</option><option value="4">4★ and up</option><option value="3">3★ and up</option>
          </select>
          <select aria-label="Sort" value={filters.sort} onChange={(e) => set({ sort: e.target.value as ListingFilters['sort'] })}>
            <option value="popular">Most installed</option><option value="rating">Top rated</option><option value="newest">Newest</option>
          </select>
          <label><input type="checkbox" checked={filters.verified_only} onChange={(e) => set({ verified_only: e.target.checked })} /> Verified publishers</label>
        </div>
        {listings.loading && !listings.data ? <Loading /> : null}
        {listings.data && listings.data.length === 0 ? <Empty>Nothing matches. Published items appear here after moderation.</Empty> : null}
        {(listings.data ?? []).map((l) => (
          <div key={l.id} className="panel-card">
            <strong>{l.name}</strong> <Badge value={l.kind} /> {l.publisher.verified ? <Badge value="verified" /> : null}
            {l.installed ? <> <Badge value="installed" /></> : null}
            <p>{l.summary}</p>
            <p className="panel-muted">
              {l.publisher.display_name} · v{l.version} · {price(l)} · {l.install_count} installs · {rating(l)}
            </p>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy}
              onClick={() => { void openListing(() => getListing(requestAuthenticated, l.id)); }}>
              View details
            </button>
          </div>
        ))}
      </Card>
      <Card title="My installs">
        {installs.data && installs.data.length === 0 ? <Empty>You have not installed anything yet.</Empty> : null}
        {(installs.data ?? []).map((i) => (
          <InstallRow key={`${i.id}-${i.installed_version}-${JSON.stringify(i.config)}`} install={i} onChange={refresh} />
        ))}
      </Card>
    </div>
  );
}

