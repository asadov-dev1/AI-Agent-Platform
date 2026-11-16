'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { buyListing } from '@/lib/api/billing';
import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import {
  checkHealth, getConnection, getListing, installListing, listCategories, listInstalls, searchListings, setApiKey,
  setInstallEnabled, uninstallListing, updateInstall, type Install, type Listing, type ListingDetail, type ListingKind,
} from '@/lib/api/marketplace';
import { useAction, useLoader } from '@/lib/use-loader';

const KINDS: Array<{ value: ListingKind | ''; label: string }> = [
  { value: '', label: 'All types' }, { value: 'agent', label: 'Agents' }, { value: 'tool', label: 'Tools' },
  { value: 'workflow_template', label: 'Workflow templates' }, { value: 'integration', label: 'Integrations' },
];
const price = (l: Listing): string => (l.pricing_model === 'free' ? 'Free' : `${(l.price_cents / 100).toFixed(2)} ${l.currency}`);

/** Install requires the user to explicitly accept the exact declared capabilities. */
function ConsentPanel({ listing, onDone, onCancel }: { listing: ListingDetail; onDone: () => void; onCancel: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [accepted, setAccepted] = useState(false);
  const { busy, act } = useAction(setError);
  const paid = listing.pricing_model === 'paid';
  return (
    <Card title={`Install ${listing.name} ${listing.version ?? ''}`}>
      <ErrorNote message={error} />
      <p className="panel-muted">By {listing.publisher.display_name}{listing.publisher.verified ? ' (verified)' : ''} · risk: <Badge value={listing.risk_level ?? 'low'} /></p>
      <p>This item declares it needs:</p>
      <ul>{listing.capabilities.map((c) => <li key={c}><code className="panel-mono">{c}</code></li>)}</ul>
      {paid ? (
        <p role="status">
          This is a paid listing ({price(listing)}). Buy it first; once the payment is confirmed you can install it.{' '}
          <button type="button" className="button-secondary panel-button-sm" disabled={busy}
            onClick={() => { void act(async () => { window.location.assign((await buyListing(requestAuthenticated, listing.id)).url); }); }}>
            Buy for {price(listing)}
          </button>
        </p>
      ) : null}
      {!listing.compatible ? <p role="status">This item needs a newer platform version.</p> : null}
      <label className="panel-row">
        <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
        I understand and grant exactly these capabilities.
      </label>
      <div className="panel-row">
        <button type="button" className="button-primary panel-button-sm" disabled={busy || !accepted || !listing.compatible}
          onClick={() => { void act(async () => { await installListing(requestAuthenticated, listing.id, listing.capabilities); onDone(); }); }}>
          Install
        </button>
        <button type="button" className="button-quiet panel-button-sm" onClick={onCancel}>Cancel</button>
      </div>
    </Card>
  );
}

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

export function DeveloperMarketplace(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState('');
  const [kind, setKind] = useState<ListingKind | ''>('');
  const [category, setCategory] = useState('');
  const [verified, setVerified] = useState(false);
  const [detail, setDetail] = useState<ListingDetail | null>(null);
  const { busy, act } = useAction(setError);
  const listings = useLoader((r) => searchListings(r, { q, kind, category, verified_only: verified }), [q, kind, category, verified]);
  const categories = useLoader((r) => listCategories(r));
  const installs = useLoader((r) => listInstalls(r));

  const refresh = async () => { await Promise.all([listings.reload(), installs.reload()]); };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? listings.error ?? installs.error} />
      {detail ? <ConsentPanel listing={detail} onCancel={() => setDetail(null)} onDone={() => { setDetail(null); void refresh(); }} /> : null}
      <Card title="Browse the marketplace">
        <div className="panel-row">
          <input type="search" aria-label="Search" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} />
          <select aria-label="Type" value={kind} onChange={(e) => setKind(e.target.value as ListingKind | '')}>
            {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
          </select>
          <select aria-label="Category" value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="">All categories</option>
            {(categories.data ?? []).map((c) => <option key={c.category} value={c.category}>{c.category} ({c.count})</option>)}
          </select>
          <label><input type="checkbox" checked={verified} onChange={(e) => setVerified(e.target.checked)} /> Verified publishers</label>
        </div>
        {listings.loading && !listings.data ? <Loading /> : null}
        {listings.data && listings.data.length === 0 ? <Empty>Nothing matches. Published items appear here after moderation.</Empty> : null}
        {(listings.data ?? []).map((l) => (
          <div key={l.id} className="panel-card">
            <strong>{l.name}</strong> <Badge value={l.kind} /> {l.publisher.verified ? <Badge value="verified" /> : null}
            <p>{l.summary}</p>
            <p className="panel-muted">
              {l.publisher.display_name} · v{l.version} · {price(l)} · {l.install_count} installs ·{' '}
              {l.rating_average !== null ? `${l.rating_average}★ (${l.rating_count})` : 'no ratings'}
            </p>
            {l.installed ? <Badge value="installed" /> : (
              <button type="button" className="button-primary panel-button-sm" disabled={busy}
                onClick={() => { void act(async () => { setDetail(await getListing(requestAuthenticated, l.id)); }); }}>
                Review &amp; install
              </button>
            )}
          </div>
        ))}
      </Card>
      <Card title="My installs">
        {installs.data && installs.data.length === 0 ? <Empty>You have not installed anything yet.</Empty> : null}
        {(installs.data ?? []).map((i) => (
          <div key={i.id} className="panel-card">
            <strong>{i.listing_name}</strong> <Badge value={i.kind} /> <Badge value={i.status} /> · v{i.installed_version}
            {i.update_available ? <span> · update to v{i.published_version} available</span> : null}
            <div className="panel-row">
              {i.status !== 'suspended' ? (
                <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                  onClick={() => { void act(async () => { await setInstallEnabled(requestAuthenticated, i.id, i.status !== 'enabled'); await refresh(); }); }}>
                  {i.status === 'enabled' ? 'Disable' : 'Enable'}
                </button>
              ) : <span className="panel-muted">Suspended by moderation</span>}
              {i.update_available || i.status === 'suspended' ? (
                <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                  onClick={() => { void act(async () => {
                    const live = await getListing(requestAuthenticated, i.listing_id);
                    const widened = live.capabilities.some((c) => !i.granted_capabilities.includes(c));
                    if (widened && !window.confirm(`The new version needs additional capabilities:\n${live.capabilities.join('\n')}\n\nGrant them?`)) return;
                    await updateInstall(requestAuthenticated, i.id, live.capabilities);
                    await refresh();
                  }); }}>
                  Update
                </button>
              ) : null}
              <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                onClick={() => { if (window.confirm(`Uninstall ${i.listing_name}?`)) void act(async () => { await uninstallListing(requestAuthenticated, i.id); await refresh(); }); }}>
                Uninstall
              </button>
            </div>
            {i.kind === 'integration' && i.status === 'enabled' ? <IntegrationControls install={i} /> : null}
          </div>
        ))}
      </Card>
    </div>
  );
}
