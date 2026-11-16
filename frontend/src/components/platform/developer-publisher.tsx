'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  createListing, createVersion, getPublisher, getPublisherAnalytics, listingHistory, listOwnListings, listVersions,
  moderateListing, moderationQueue, registerPublisher, reviewVersion, rollbackListing, submitVersion, yankVersion,
  type ListingKind, type OwnListing,
} from '@/lib/api/marketplace';
import { useAction, useLoader } from '@/lib/use-loader';

const PLACEHOLDER: Record<ListingKind, string> = {
  agent: '{"system_prompt":"You are a helpful agent that …","allowed_tool_ids":["calculator"]}',
  tool: '{"runtime":"sandbox","language":"python","description":"…","code":"print(1)"}',
  workflow_template: '{"definition":{"steps":[{"id":"s1","agent_id":"general_agent","prompt":"{{input}}"}]}}',
  integration: '{"base_url":"https://api.example.com","auth":{"type":"api_key","header":"X-Api-Key","prefix":""}}',
};

function ListingVersions({ listing, onChange }: { listing: OwnListing; onChange: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState('1.0.0');
  const [caps, setCaps] = useState('');
  const [content, setContent] = useState(PLACEHOLDER[listing.kind]);
  const versions = useLoader((r) => listVersions(r, listing.id), [listing.id, listing.status]);
  const history = useLoader((r) => listingHistory(r, listing.id), [listing.id, listing.status]);
  const { busy, act } = useAction(setError);

  const create = (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    let parsed: Record<string, unknown>;
    try { parsed = JSON.parse(content) as Record<string, unknown>; } catch { setError('Content must be valid JSON.'); return; }
    void act(async () => {
      await createVersion(requestAuthenticated, listing.id, {
        version, capabilities: caps.split(/[\s,]+/).filter(Boolean), content: parsed,
      });
      await versions.reload();
    });
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? versions.error} />
      {(versions.data ?? []).map((v) => (
        <div key={v.id} className="panel-row">
          <strong>v{v.version}</strong> <Badge value={v.status} /> <Badge value={v.risk_level} />
          {v.review_note ? <span className="panel-muted">“{v.review_note}”</span> : null}
          {v.status === 'draft' ? <button type="button" className="button-secondary panel-button-sm" disabled={busy}
            onClick={() => { void act(async () => { await submitVersion(requestAuthenticated, listing.id, v.id); await versions.reload(); onChange(); }); }}>Submit for review</button> : null}
          {v.status === 'approved' && listing.published_version_id !== v.id && listing.status === 'published' ? (
            <button type="button" className="button-secondary panel-button-sm" disabled={busy}
              onClick={() => { void act(async () => { await rollbackListing(requestAuthenticated, listing.id, v.id); await versions.reload(); onChange(); }); }}>Make live</button>) : null}
          {v.status === 'approved' ? <button type="button" className="button-quiet panel-button-sm" disabled={busy}
            onClick={() => { const note = window.prompt('Why is this version being withdrawn?'); if (note) void act(async () => { await yankVersion(requestAuthenticated, listing.id, v.id, note); await versions.reload(); onChange(); }); }}>Yank</button> : null}
          {listing.published_version_id === v.id ? <Badge value="live" /> : null}
        </div>
      ))}
      <form className="panel-stack" onSubmit={create}>
        <div className="panel-row">
          <input aria-label="Version" value={version} onChange={(e) => setVersion(e.target.value)} placeholder="1.0.0" />
          <input aria-label="Capabilities" value={caps} onChange={(e) => setCaps(e.target.value)} placeholder="Declared capabilities, e.g. tool:calculator" />
        </div>
        <textarea aria-label="Package content (JSON)" rows={5} value={content} onChange={(e) => setContent(e.target.value)} />
        <button type="submit" className="button-primary panel-button-sm" disabled={busy}>Save draft version</button>
      </form>
      {history.data && history.data.length > 0 ? (
        <details><summary>Moderation &amp; release history</summary>
          <ul>{history.data.map((e) => <li key={e.id}>{formatDate(e.created_at)} — {e.action}{e.note ? `: ${e.note}` : ''}</li>)}</ul>
        </details>
      ) : null}
    </div>
  );
}

function PublisherDashboard(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({ kind: 'agent' as ListingKind, slug: '', name: '', summary: '', category: 'productivity' });
  const [open, setOpen] = useState<number | null>(null);
  const listings = useLoader((r) => listOwnListings(r));
  const analytics = useLoader((r) => getPublisherAnalytics(r));
  const { busy, act } = useAction(setError);
  const stats = new Map((analytics.data?.listings ?? []).map((a) => [a.listing_id, a]));

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? listings.error ?? analytics.error} />
      <Card title="Create a listing">
        <form className="panel-row" onSubmit={(e: FormEvent) => {
          e.preventDefault();
          void act(async () => { await createListing(requestAuthenticated, form); await listings.reload(); });
        }}>
          <select aria-label="Type" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as ListingKind })}>
            <option value="agent">Agent</option><option value="tool">Tool</option>
            <option value="workflow_template">Workflow template</option><option value="integration">Integration</option>
          </select>
          <input aria-label="Slug" placeholder="slug-like-this" value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} />
          <input aria-label="Name" placeholder="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <input aria-label="Summary" placeholder="One-line summary" value={form.summary} onChange={(e) => setForm({ ...form, summary: e.target.value })} />
          <input aria-label="Category" placeholder="category" value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })} />
          <button type="submit" className="button-primary panel-button-sm" disabled={busy}>Create draft</button>
        </form>
      </Card>
      <Card title="Your listings">
        {listings.loading && !listings.data ? <Loading /> : null}
        {listings.data && listings.data.length === 0 ? <Empty>No listings yet.</Empty> : null}
        {(listings.data ?? []).map((l) => {
          const s = stats.get(l.id);
          return (
            <div key={l.id} className="panel-card">
              <strong>{l.name}</strong> <Badge value={l.kind} /> <Badge value={l.status} />
              <p className="panel-muted">
                {l.install_count} installs ({s?.active_installs ?? 0} active) ·{' '}
                {l.rating_average !== null ? `${l.rating_average}★ (${l.rating_count})` : 'no ratings'} · 30-day usage:{' '}
                {s && Object.keys(s.usage_30d).length > 0 ? Object.entries(s.usage_30d).map(([k, n]) => `${k} ${n}`).join(', ') : 'none'}
              </p>
              <button type="button" className="button-secondary panel-button-sm" aria-expanded={open === l.id}
                onClick={() => setOpen(open === l.id ? null : l.id)}>{open === l.id ? 'Hide versions' : 'Versions & releases'}</button>
              {open === l.id ? <ListingVersions listing={l} onChange={() => { void listings.reload(); void analytics.reload(); }} /> : null}
            </div>
          );
        })}
      </Card>
    </div>
  );
}

function Moderation(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const queue = useLoader((r) => moderationQueue(r));
  const { busy, act } = useAction(setError);
  return (
    <Card title="Review queue">
      <ErrorNote message={error ?? queue.error} />
      {queue.data && queue.data.length === 0 ? <Empty>Nothing awaiting review.</Empty> : null}
      {(queue.data ?? []).map((item) => (
        <div key={item.version.id} className="panel-card">
          <strong>{item.listing.name}</strong> v{item.version.version} <Badge value={item.listing.kind} /> <Badge value={item.version.risk_level} />
          <p className="panel-muted">by {item.publisher.display_name}{item.publisher.verified ? ' (verified)' : ''} · capabilities: {item.version.capabilities.join(', ') || 'none'}</p>
          <details><summary>Package content</summary><pre className="panel-mono">{JSON.stringify(item.version.content, null, 2)}</pre></details>
          <div className="panel-row">
            <button type="button" className="button-primary panel-button-sm" disabled={busy}
              onClick={() => { void act(async () => { await reviewVersion(requestAuthenticated, item.version.id, true, ''); await queue.reload(); }); }}>Approve</button>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy}
              onClick={() => { const n = window.prompt('Reason for rejection'); if (n) void act(async () => { await reviewVersion(requestAuthenticated, item.version.id, false, n); await queue.reload(); }); }}>Reject</button>
            <button type="button" className="button-quiet panel-button-sm" disabled={busy}
              onClick={() => { const n = window.prompt('Reason for suspension'); if (n) void act(async () => { await moderateListing(requestAuthenticated, item.listing.id, 'suspend', n); await queue.reload(); }); }}>Suspend listing</button>
          </div>
        </div>
      ))}
    </Card>
  );
}

export function DeveloperPublisher({ isAdmin }: { isAdmin: boolean }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [slug, setSlug] = useState('');
  const [name, setName] = useState('');
  const publisher = useLoader(async (r) => {
    try { return await getPublisher(r); } catch { return null; }
  });
  const { busy, act } = useAction(setError);
  if (publisher.loading && publisher.data === null) return <Loading />;
  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {publisher.data ? (
        <>
          <p className="panel-muted">Publishing as <strong>{publisher.data.display_name}</strong> ({publisher.data.slug})
            {publisher.data.verified ? ' · verified' : ''}{publisher.data.suspended ? ' · suspended' : ''}</p>
          <PublisherDashboard />
        </>
      ) : (
        <Card title="Become a publisher">
          <form className="panel-row" onSubmit={(e: FormEvent) => {
            e.preventDefault();
            void act(async () => { await registerPublisher(requestAuthenticated, slug, name); await publisher.reload(); });
          }}>
            <input aria-label="Publisher slug" placeholder="publisher-slug" value={slug} onChange={(e) => setSlug(e.target.value)} />
            <input aria-label="Display name" placeholder="Display name" value={name} onChange={(e) => setName(e.target.value)} />
            <button type="submit" className="button-primary panel-button-sm" disabled={busy || slug.length < 3 || name.length < 2}>Register</button>
          </form>
        </Card>
      )}
      {isAdmin ? <Moderation /> : null}
    </div>
  );
}
