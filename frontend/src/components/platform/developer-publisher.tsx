'use client';

import { ListingPricing, PublisherEarnings } from '@/components/platform/marketplace-commerce';
import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  createListing, createVersion, getPublisher, getPublisherAnalytics, listingHistory, listOwnListings, listVersions,
  moderateListing, moderationQueue, registerPublisher, removeReview, reportedReviews, restoreReview, reviewVersion,
  rollbackListing, submitVersion, updateListing, updatePublisher, yankVersion,
  type ListingKind, type OwnListing, type Visibility,
} from '@/lib/api/marketplace';
import { useAction, useLoader } from '@/lib/use-loader';

const PLACEHOLDER: Record<ListingKind, string> = {
  agent: '{"system_prompt":"You are a helpful agent that …","allowed_tool_ids":["calculator"]}',
  tool: '{"runtime":"sandbox","language":"python","description":"…","code":"print(1)"}',
  workflow_template: '{"definition":{"steps":[{"id":"s1","agent_id":"general_agent","prompt":"{{input}}"}]}}',
  integration: '{"base_url":"https://api.example.com","auth":{"type":"api_key","header":"X-Api-Key","prefix":""}}',
};

const VISIBILITY_HELP: Record<Visibility, string> = {
  public: 'Public — searchable by everyone',
  unlisted: 'Unlisted — only people with the link',
  private: 'Private — only you',
};

/** Structured editor for agent packages: builds the JSON content and derives the declared capabilities. */
function AgentPackageForm({ onBuilt }: { onBuilt: (content: Record<string, unknown>, caps: string[]) => void }): ReactElement {
  const [prompt, setPrompt] = useState('');
  const [tools, setTools] = useState('');
  const [model, setModel] = useState('');
  const [skills, setSkills] = useState('');
  const [toolCalling, setToolCalling] = useState(false);
  const [minContext, setMinContext] = useState('');
  const [schema, setSchema] = useState('[]');
  const [promptPublic, setPromptPublic] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const build = () => {
    let configSchema: unknown;
    try { configSchema = JSON.parse(schema || '[]'); } catch { setError('Settings schema must be a JSON array.'); return; }
    if (!Array.isArray(configSchema)) { setError('Settings schema must be a JSON array.'); return; }
    setError(null);
    const toolIds = tools.split(/[\s,]+/).filter(Boolean);
    onBuilt({
      system_prompt: prompt, allowed_tool_ids: toolIds, default_model: model || null,
      skills: skills.split('\n').map((x) => x.trim()).filter(Boolean),
      model_requirements: { requires_tool_calling: toolCalling, min_context_tokens: minContext ? Number(minContext) : null, preferred_models: [] },
      config_schema: configSchema, prompt_public: promptPublic,
    }, toolIds.map((t) => `tool:${t}`));
  };
  return (
    <fieldset className="panel-stack">
      <legend>Agent package</legend>
      <ErrorNote message={error} />
      <textarea aria-label="System prompt" rows={5} placeholder="System prompt (private unless you choose to show it)" value={prompt} onChange={(e) => setPrompt(e.target.value)} />
      <div className="panel-row">
        <input aria-label="Tool ids" placeholder="Tool ids, e.g. calculator web_search" value={tools} onChange={(e) => setTools(e.target.value)} />
        <input aria-label="Default model" placeholder="Default model (optional)" value={model} onChange={(e) => setModel(e.target.value)} />
        <input aria-label="Minimum context tokens" type="number" placeholder="Min context tokens" value={minContext} onChange={(e) => setMinContext(e.target.value)} />
        <label><input type="checkbox" checked={toolCalling} onChange={(e) => setToolCalling(e.target.checked)} /> Needs tool calling</label>
      </div>
      <textarea aria-label="Capabilities" rows={3} placeholder="Capabilities, one per line (shown on the listing)" value={skills} onChange={(e) => setSkills(e.target.value)} />
      <textarea aria-label="Settings schema (JSON)" rows={3} value={schema} onChange={(e) => setSchema(e.target.value)}
        placeholder='[{"key":"tone","label":"Tone","type":"enum","options":["formal","casual"],"required":true}]' />
      <label><input type="checkbox" checked={promptPublic} onChange={(e) => setPromptPublic(e.target.checked)} /> Show the prompt publicly</label>
      <button type="button" className="button-secondary panel-button-sm" onClick={build}>Use these fields</button>
    </fieldset>
  );
}

function ListingVersions({ listing, onChange }: { listing: OwnListing; onChange: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState('1.0.0');
  const [caps, setCaps] = useState('');
  const [content, setContent] = useState(PLACEHOLDER[listing.kind]);
  const [changelog, setChangelog] = useState('');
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
        version, changelog, capabilities: caps.split(/[\s,]+/).filter(Boolean), content: parsed,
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
      {listing.kind === 'agent' ? (
        <AgentPackageForm onBuilt={(built, derived) => { setContent(JSON.stringify(built, null, 2)); setCaps(derived.join(' ')); }} />
      ) : null}
      <form className="panel-stack" onSubmit={create}>
        <div className="panel-row">
          <input aria-label="Version" value={version} onChange={(e) => setVersion(e.target.value)} placeholder="1.0.0" />
          <input aria-label="Capabilities" value={caps} onChange={(e) => setCaps(e.target.value)} placeholder="Declared capabilities, e.g. tool:calculator" />
        </div>
        <input aria-label="Changelog" maxLength={2000} placeholder="What changed in this version?" value={changelog} onChange={(e) => setChangelog(e.target.value)} />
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
  const [form, setForm] = useState({ kind: 'agent' as ListingKind, slug: '', name: '', summary: '', description: '', category: 'productivity', visibility: 'public' as Visibility });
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
          <select aria-label="Visibility" value={form.visibility} onChange={(e) => setForm({ ...form, visibility: e.target.value as Visibility })}>
            {(Object.keys(VISIBILITY_HELP) as Visibility[]).map((v) => <option key={v} value={v}>{VISIBILITY_HELP[v]}</option>)}
          </select>
          <textarea aria-label="Description" rows={2} maxLength={8000} placeholder="Full description" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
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
              <strong>{l.name}</strong> <Badge value={l.kind} /> <Badge value={l.status} />{' '}
              <select aria-label={`Visibility of ${l.name}`} value={l.visibility} disabled={busy}
                onChange={(e) => { const visibility = e.target.value as Visibility; void act(async () => { await updateListing(requestAuthenticated, l.id, { visibility }); await listings.reload(); }); }}>
                {(Object.keys(VISIBILITY_HELP) as Visibility[]).map((v) => <option key={v} value={v}>{VISIBILITY_HELP[v]}</option>)}
              </select>
              {l.visibility === 'unlisted' ? <span className="panel-muted"> Link: <code className="panel-mono">/marketplace?listing={l.slug}</code></span> : null}
              <p className="panel-muted">
                {l.install_count} installs ({s?.active_installs ?? 0} active) ·{' '}
                {l.rating_average !== null ? `${l.rating_average}★ (${l.rating_count})` : 'no ratings'} · 30-day usage:{' '}
                {s && Object.keys(s.usage_30d).length > 0 ? Object.entries(s.usage_30d).map(([k, n]) => `${k} ${n}`).join(', ') : 'none'}
              </p>
              <ListingPricing key={`${l.id}-${l.updated_at}`} listing={l} onSaved={() => { void listings.reload(); }} />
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

export function ReportedReviews(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const reported = useLoader((r) => reportedReviews(r));
  const { busy, act } = useAction(setError);
  return (
    <Card title="Reported reviews">
      <ErrorNote message={error ?? reported.error} />
      {reported.data && reported.data.length === 0 ? <Empty>No reported reviews.</Empty> : null}
      {(reported.data ?? []).map((r) => (
        <div key={r.id} className="panel-card">
          <strong>{'★'.repeat(r.rating)}</strong> by {r.reviewer} on listing #{r.listing_id} {r.hidden ? <Badge value="hidden" /> : null}
          <p>{r.body || <span className="panel-muted">(no text)</span>}</p>
          <p className="panel-muted">{r.report_count} reports: {r.reasons.join(' · ')}</p>
          <div className="panel-row">
            <button type="button" className="button-secondary panel-button-sm" disabled={busy}
              onClick={() => { void act(async () => { await restoreReview(requestAuthenticated, r.id); await reported.reload(); }); }}>Keep (clear reports)</button>
            <button type="button" className="button-quiet panel-button-sm" disabled={busy}
              onClick={() => { if (window.confirm('Delete this review?')) void act(async () => { await removeReview(requestAuthenticated, r.id); await reported.reload(); }); }}>Delete</button>
          </div>
        </div>
      ))}
    </Card>
  );
}

function PublisherBio({ bio, onSaved }: { bio: string | null; onSaved: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [value, setValue] = useState(bio ?? '');
  const { busy, act } = useAction(setError);
  return (
    <form className="panel-row" onSubmit={(e: FormEvent) => { e.preventDefault(); void act(async () => { await updatePublisher(requestAuthenticated, { bio: value }); onSaved(); }); }}>
      <ErrorNote message={error} />
      <input aria-label="Publisher bio" maxLength={500} placeholder="Public bio shown on your publisher profile" value={value} onChange={(e) => setValue(e.target.value)} />
      <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Save bio</button>
    </form>
  );
}

export function Moderation(): ReactElement {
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
            {publisher.data.verified ? ' · verified' : ''}{publisher.data.suspended ? ' · suspended' : ''}
            {' '}· <a href={`/marketplace?publisher=${publisher.data.slug}`}>public profile</a></p>
          <PublisherBio bio={publisher.data.bio} onSaved={() => { void publisher.reload(); }} />
          <PublisherDashboard />
          <PublisherEarnings />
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
      {isAdmin ? <><Moderation /><ReportedReviews /></> : null}
    </div>
  );
}
