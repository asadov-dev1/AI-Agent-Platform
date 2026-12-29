'use client';

import Link from 'next/link';
import { useState, type FormEvent, type ReactElement } from 'react';

import { buyListing } from '@/lib/api/billing';
import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  deleteOwnReview, getPublisherProfile, installListing, listReviews, reportReview, reviewListing,
  type ConfigField, type ConfigValues, type Listing, type ListingDetail,
} from '@/lib/api/marketplace';
import { useAction, useLoader } from '@/lib/use-loader';

export const price = (l: Listing): string => {
  if (l.pricing_model === 'free') return 'Free';
  const amount = `${(l.price_cents / 100).toFixed(2)} ${l.currency}`;
  if (l.pricing_model !== 'subscription') return amount;
  const trial = l.trial_days ? ` (${l.trial_days}-day trial)` : '';
  return `${amount}/${l.billing_interval ?? 'month'}${trial}`;
};
export const rating = (l: { rating_average: number | null; rating_count: number }): string =>
  (l.rating_average !== null ? `${l.rating_average}★ (${l.rating_count})` : 'no ratings');

const asStrings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []);
export const configSchemaOf = (content: Record<string, unknown> | null): ConfigField[] =>
  (Array.isArray(content?.config_schema) ? (content.config_schema as ConfigField[]) : []);

export function initialConfig(schema: ConfigField[], current: Record<string, unknown> = {}): ConfigValues {
  const out: ConfigValues = {};
  for (const f of schema) {
    const v = current[f.key] ?? f.default;
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') out[f.key] = v;
  }
  return out;
}

/** Renders an agent's config schema as form controls. Values are plain settings, never secrets. */
export function ConfigFields({ schema, value, onChange }: {
  schema: ConfigField[]; value: ConfigValues; onChange: (next: ConfigValues) => void;
}): ReactElement | null {
  if (schema.length === 0) return null;
  const set = (key: string, v: string | number | boolean | undefined) => {
    const next = { ...value };
    if (v === undefined || v === '') delete next[key]; else next[key] = v;
    onChange(next);
  };
  return (
    <fieldset className="panel-stack">
      <legend>Settings</legend>
      {schema.map((f) => {
        const id = `cfg-${f.key}`;
        const label = `${f.label}${f.required ? ' *' : ''}`;
        let control: ReactElement;
        if (f.type === 'boolean') {
          control = <input id={id} type="checkbox" checked={value[f.key] === true} onChange={(e) => set(f.key, e.target.checked)} />;
        } else if (f.type === 'enum') {
          control = (
            <select id={id} value={String(value[f.key] ?? '')} onChange={(e) => set(f.key, e.target.value)}>
              <option value="">Choose…</option>
              {(f.options ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
          );
        } else if (f.type === 'number') {
          control = <input id={id} type="number" value={value[f.key] === undefined ? '' : String(value[f.key])}
            onChange={(e) => set(f.key, e.target.value === '' ? undefined : Number(e.target.value))} />;
        } else {
          control = <input id={id} maxLength={500} value={String(value[f.key] ?? '')} onChange={(e) => set(f.key, e.target.value)} />;
        }
        return (
          <div key={f.key} className="panel-row">
            <label htmlFor={id}>{label}</label>{control}
            {f.description ? <span className="panel-muted">{f.description}</span> : null}
          </div>
        );
      })}
    </fieldset>
  );
}

/** Install requires explicit acceptance of exactly the declared capabilities. */
function InstallBox({ listing, onInstalled }: { listing: ListingDetail; onInstalled: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [accepted, setAccepted] = useState(false);
  const schema = configSchemaOf(listing.content);
  const [config, setConfig] = useState<ConfigValues>(() => initialConfig(schema));
  const { busy, act } = useAction(setError);
  const needsPayment = listing.pricing_model !== 'free' && !listing.entitled;
  const subscription = listing.pricing_model === 'subscription';
  return (
    <Card title={`Install v${listing.version ?? ''}`}>
      <ErrorNote message={error} />
      <p>This item declares it needs:</p>
      {listing.capabilities.length === 0 ? <p className="panel-muted">No capabilities.</p> : (
        <ul>{listing.capabilities.map((c) => <li key={c}><code className="panel-mono">{c}</code></li>)}</ul>
      )}
      <p className="panel-muted">Risk: <Badge value={listing.risk_level ?? 'low'} />. Approval-gated tools still ask you before each use; runs count toward your quotas.</p>
      {needsPayment ? (
        <p role="status">
          {subscription
            ? `Subscription listing (${price(listing)}). Subscribe first; once the payment provider confirms it you can install and run it.`
            : `Paid listing (${price(listing)}). Buy it first; once the payment is confirmed you can install it.`}{' '}
          <button type="button" className="button-secondary panel-button-sm" disabled={busy}
            onClick={() => { void act(async () => { window.location.assign((await buyListing(requestAuthenticated, listing.id)).url); }); }}>
            {subscription ? `Subscribe for ${price(listing)}` : `Buy for ${price(listing)}`}
          </button>
        </p>
      ) : null}
      {!listing.compatible ? <p role="status">This item needs a newer platform version.</p> : null}
      <ConfigFields schema={schema} value={config} onChange={setConfig} />
      <label className="panel-row">
        <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
        I understand and grant exactly these capabilities.
      </label>
      <button type="button" className="button-primary panel-button-sm" disabled={busy || !accepted || !listing.compatible || needsPayment}
        onClick={() => { void act(async () => { await installListing(requestAuthenticated, listing.id, listing.capabilities, config); onInstalled(); }); }}>
        Install
      </button>
    </Card>
  );
}

function Reviews({ listing, onChange }: { listing: ListingDetail; onChange: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [stars, setStars] = useState(5);
  const [body, setBody] = useState('');
  const reviews = useLoader((r) => listReviews(r, listing.id), [listing.id]);
  const { busy, act } = useAction(setError);
  const own = (reviews.data ?? []).find((r) => r.own);
  return (
    <Card title="Ratings & reviews">
      <ErrorNote message={error ?? reviews.error} />
      {listing.installed ? (
        <form className="panel-stack" onSubmit={(e: FormEvent) => {
          e.preventDefault();
          void act(async () => { await reviewListing(requestAuthenticated, listing.id, stars, body); setBody(''); await reviews.reload(); onChange(); });
        }}>
          <div className="panel-row">
            <label htmlFor="review-stars">{own ? 'Update your rating' : 'Your rating'}</label>
            <select id="review-stars" value={stars} onChange={(e) => setStars(Number(e.target.value))}>
              {[5, 4, 3, 2, 1].map((n) => <option key={n} value={n}>{n}★</option>)}
            </select>
          </div>
          <textarea aria-label="Review" rows={3} maxLength={2000} placeholder="What worked, what didn't?" value={body} onChange={(e) => setBody(e.target.value)} />
          <div className="panel-row">
            <button type="submit" className="button-primary panel-button-sm" disabled={busy}>{own ? 'Update review' : 'Post review'}</button>
            {own ? <button type="button" className="button-quiet panel-button-sm" disabled={busy}
              onClick={() => { void act(async () => { await deleteOwnReview(requestAuthenticated, listing.id); await reviews.reload(); onChange(); }); }}>Delete my review</button> : null}
          </div>
        </form>
      ) : <p className="panel-muted">Install this item to rate and review it.</p>}
      {reviews.loading && !reviews.data ? <Loading /> : null}
      {reviews.data && reviews.data.length === 0 ? <Empty>No reviews yet.</Empty> : null}
      {(reviews.data ?? []).map((r) => (
        <div key={r.id} className="panel-card">
          <strong>{'★'.repeat(r.rating)}</strong> <span className="panel-muted">{r.reviewer} · {formatDate(r.updated_at)}</span>
          {r.body ? <p>{r.body}</p> : null}
          {!r.own ? (
            <button type="button" className="button-quiet panel-button-sm" disabled={busy}
              onClick={() => {
                const reason = window.prompt('Why should moderators look at this review? (spam, abuse, off-topic…)');
                if (reason && reason.trim().length >= 3) void act(async () => { await reportReview(requestAuthenticated, listing.id, r.id, reason.trim()); window.alert('Thanks — the review was reported.'); });
              }}>
              Report
            </button>
          ) : null}
        </div>
      ))}
    </Card>
  );
}

/** Full listing page: package facts (never the private prompt), versions, reviews and install. */
export function ListingDetailView({ listing, onBack, onPublisher, onChange, onInstalled }: {
  listing: ListingDetail; onBack: () => void; onPublisher: (slug: string) => void; onChange: () => void;
  onInstalled?: () => void;
}): ReactElement {
  const c = listing.content ?? {};
  const skills = asStrings(c.skills);
  const tools = asStrings(c.allowed_tool_ids);
  const req = (c.model_requirements ?? {}) as { requires_tool_calling?: boolean; min_context_tokens?: number | null; preferred_models?: string[] };
  const shareUrl = `/marketplace?listing=${listing.slug}`;
  return (
    <div className="panel-stack">
      <div className="panel-row"><button type="button" className="button-quiet panel-button-sm" onClick={onBack}>← Back to marketplace</button></div>
      <Card title={listing.name}>
        <p>
          <Badge value={listing.kind} /> <Badge value={listing.category} />{' '}
          {listing.visibility !== 'public' ? <Badge value={listing.visibility} /> : null}{' '}
          {listing.installed ? <Badge value="installed" /> : null}
        </p>
        <p>{listing.summary}</p>
        <p className="panel-muted">
          By{' '}
          <button type="button" className="button-quiet panel-button-sm" onClick={() => onPublisher(listing.publisher.slug)}>
            {listing.publisher.display_name}{listing.publisher.verified ? ' ✓' : ''}
          </button>
          {' '}· v{listing.version} · {price(listing)} · {listing.install_count} installs · {listing.run_count_30d} runs (30 days) · {rating(listing)}
        </p>
        {listing.description ? <p style={{ whiteSpace: 'pre-wrap' }}>{listing.description}</p> : null}
        {listing.tags.length > 0 ? <p className="panel-muted">Tags: {listing.tags.join(', ')}</p> : null}
        {listing.kind === 'agent' ? (
          <dl>
            {skills.length > 0 ? <><dt>Capabilities</dt><dd><ul>{skills.map((s) => <li key={s}>{s}</li>)}</ul></dd></> : null}
            <dt>Tools</dt><dd>{tools.length > 0 ? tools.join(', ') : 'None (conversation only)'}</dd>
            <dt>Model</dt>
            <dd>
              {typeof c.default_model === 'string' ? `Default ${c.default_model}. ` : 'Uses your default model. '}
              {req.requires_tool_calling ? 'Needs a tool-calling model. ' : ''}
              {req.min_context_tokens ? `At least ${req.min_context_tokens.toLocaleString()} tokens of context. ` : ''}
              {req.preferred_models && req.preferred_models.length > 0 ? `Works best with ${req.preferred_models.join(', ')}.` : ''}
            </dd>
            {configSchemaOf(listing.content).length > 0 ? (
              <><dt>Settings you can configure</dt><dd>{configSchemaOf(listing.content).map((f) => f.label).join(', ')}</dd></>
            ) : null}
            <dt>Instructions</dt>
            <dd>{typeof c.system_prompt === 'string'
              ? <details><summary>Show prompt</summary><pre className="panel-mono" style={{ whiteSpace: 'pre-wrap' }}>{c.system_prompt}</pre></details>
              : 'Private to the publisher.'}</dd>
          </dl>
        ) : (
          <details><summary>Package content</summary><pre className="panel-mono">{JSON.stringify(c, null, 2)}</pre></details>
        )}
        {listing.changelog ? <p className="panel-muted">What&apos;s new in v{listing.version}: {listing.changelog}</p> : null}
        {listing.versions.length > 1 ? <p className="panel-muted">Released versions: {listing.versions.join(', ')}</p> : null}
        {listing.visibility === 'unlisted' ? <p className="panel-muted">Share link: <code className="panel-mono">{shareUrl}</code></p> : null}
      </Card>
      {listing.installed
        ? (
          <Card title="Installed">
            <p>
              Manage settings and versions under “My installs”.
              {listing.kind === 'agent' ? ' The agent is available in chat, workflows and goal runs.' : ''}
            </p>
            {listing.kind === 'integration' ? (
              <p><Link className="button-secondary panel-button-sm" href="/integrations">Set up credentials in Integrations</Link></p>
            ) : null}
          </Card>
        )
        : <InstallBox listing={listing} onInstalled={onInstalled ?? onChange} />}
      <Reviews listing={listing} onChange={onChange} />
    </div>
  );
}

export function PublisherProfileView({ slug, onBack, onOpen }: {
  slug: string; onBack: () => void; onOpen: (listing: Listing) => void;
}): ReactElement {
  const profile = useLoader((r) => getPublisherProfile(r, slug), [slug]);
  const p = profile.data;
  return (
    <div className="panel-stack">
      <div className="panel-row"><button type="button" className="button-quiet panel-button-sm" onClick={onBack}>← Back to marketplace</button></div>
      <ErrorNote message={profile.error} />
      {profile.loading && !p ? <Loading /> : null}
      {p ? (
        <Card title={`${p.display_name}${p.verified ? ' ✓' : ''}`}>
          {p.bio ? <p>{p.bio}</p> : null}
          <p className="panel-muted">
            {p.verified ? 'Verified publisher · ' : ''}{p.listing_count} listings · {p.total_installs} installs · {rating(p)} · since {formatDate(p.created_at)}
            {p.website ? <> · <a href={p.website} target="_blank" rel="noopener noreferrer nofollow">{p.website}</a></> : null}
          </p>
          {p.listings.length === 0 ? <Empty>No public listings.</Empty> : null}
          {p.listings.map((l) => (
            <div key={l.id} className="panel-card">
              <strong>{l.name}</strong> <Badge value={l.kind} />
              <p>{l.summary}</p>
              <p className="panel-muted">v{l.version} · {price(l)} · {l.install_count} installs · {rating(l)}</p>
              <button type="button" className="button-secondary panel-button-sm" onClick={() => onOpen(l)}>View details</button>
            </div>
          ))}
        </Card>
      ) : null}
    </div>
  );
}
