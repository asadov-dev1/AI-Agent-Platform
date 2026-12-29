'use client';

import Link from 'next/link';
import { useEffect, useRef, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import {
  ConfigFields, initialConfig, ListingDetailView, price, PublisherProfileView, rating,
} from '@/components/platform/marketplace-detail';
import {
  changeInstallVersion, checkHealth, deleteCredentials, getConnection, getListing, getListingBySlug, invokeInstall,
  listCategories, listInstalls, oauthStart, searchListings, setApiKey, setInstallConfig, setInstallEnabled,
  setOAuth2Credentials, uninstallListing,
  type ConfigValues, type Install, type ListingDetail, type ListingFilters, type ListingKind,
} from '@/lib/api/marketplace';
import { getSandbox, terminateSandbox } from '@/lib/api/sandbox';
import { listProjects } from '@/lib/api/workspaces';
import { useAction, useLoader } from '@/lib/use-loader';
import type { SandboxItem } from '@/types/api';

const KINDS: Array<{ value: ListingKind | ''; label: string }> = [
  { value: '', label: 'All types' }, { value: 'agent', label: 'Agents' }, { value: 'tool', label: 'Tools' },
  { value: 'workflow_template', label: 'Workflow templates' }, { value: 'integration', label: 'Integrations' },
];

type View = { kind: 'browse' } | { kind: 'listing'; listing: ListingDetail } | { kind: 'publisher'; slug: string };

const PENDING_OAUTH_KEY = 'pending_oauth_install_id';

function IntegrationControls({ install }: { install: Install }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [key, setKey] = useState('');
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const conn = useLoader((r) => getConnection(r, install.id), [install.id]);
  const { busy, act } = useAction(setError);
  const c = conn.data;
  const authType = c?.auth_type ?? null;
  const enabled = install.status === 'enabled';
  const dirtyOAuth = clientId.trim() !== '' || clientSecret.trim() !== '';

  const saveKey = async () => {
    setError(null); setNotice(null);
    if (key.trim().length < 8) { setError('API key must be at least 8 characters.'); return; }
    if (await act(async () => { await setApiKey(requestAuthenticated, install.id, key.trim()); })) {
      setKey('');
      await conn.reload();
      setNotice('API key saved.');
    }
  };

  const saveOAuth2 = async () => {
    setError(null); setNotice(null);
    const id = clientId.trim();
    const secret = clientSecret.trim();
    if (!id || !secret) { setError('Client ID and client secret are required.'); return; }
    if (await act(async () => { await setOAuth2Credentials(requestAuthenticated, install.id, id, secret); })) {
      setClientId(''); setClientSecret('');
      await conn.reload();
      setNotice('OAuth client credentials saved.');
    }
  };

  const connectOAuth = async () => {
    setError(null); setNotice(null);
    const redirectUri = `${window.location.origin}/integrations/callback`;
    sessionStorage.setItem(PENDING_OAUTH_KEY, String(install.id));
    try {
      const result = await oauthStart(requestAuthenticated, install.id, redirectUri);
      if (typeof result?.authorize_url !== 'string' || !/^https?:\/\//i.test(result.authorize_url)) {
        sessionStorage.removeItem(PENDING_OAUTH_KEY);
        setError('The provider did not return a valid authorization URL.');
        return;
      }
      window.location.assign(result.authorize_url);
    } catch (caught) {
      sessionStorage.removeItem(PENDING_OAUTH_KEY);
      setError(caught instanceof Error ? caught.message : 'Could not start OAuth connection.');
    }
  };

  const removeCredentials = async () => {
    setError(null); setNotice(null);
    if (!window.confirm('Remove stored credentials for this integration?')) return;
    if (await act(async () => { await deleteCredentials(requestAuthenticated, install.id); })) {
      await conn.reload();
      setNotice('Credentials removed.');
    }
  };

  const runHealth = async () => {
    setError(null); setNotice(null);
    if (await act(async () => { await checkHealth(requestAuthenticated, install.id); })) {
      await conn.reload();
      setNotice('Health check completed.');
    }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? conn.error} />
      {notice ? <div className="sa-notice" role="status">{notice}</div> : null}
      <p className="panel-muted">
        {authType ? `${authType} · ` : ''}
        {c?.connected ? `Connected (${c.hint ?? 'no key'})` : 'Not connected'}
        {c?.health_status ? ` · health: ${c.health_status}${c.health_detail ? ` (${c.health_detail})` : ''}` : ''}
      </p>
      {!enabled ? <p className="panel-muted">Enable this integration to manage credentials.</p> : null}

      {authType === 'api_key' ? (
        <form className="panel-row" onSubmit={(e: FormEvent) => { e.preventDefault(); void saveKey(); }}>
          <input
            type="password"
            autoComplete="off"
            aria-label="API key"
            placeholder="API key (stored encrypted, never shown again)"
            disabled={!enabled || busy}
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          <button type="submit" className="button-secondary panel-button-sm" disabled={!enabled || busy || key.trim().length < 8}>Save key</button>
          <button type="button" className="button-secondary panel-button-sm" disabled={!enabled || busy || !c?.connected}
            onClick={() => void runHealth()}>
            Check health
          </button>
        </form>
      ) : authType === 'oauth2' ? (
        <div className="panel-stack">
          <div className="panel-row">
            <input
              aria-label="OAuth client ID"
              placeholder="OAuth client ID"
              disabled={!enabled || busy}
              value={clientId}
              onChange={(e) => setClientId(e.target.value)}
            />
            <input
              type="password"
              autoComplete="off"
              aria-label="OAuth client secret"
              placeholder="OAuth client secret"
              disabled={!enabled || busy}
              value={clientSecret}
              onChange={(e) => setClientSecret(e.target.value)}
            />
          </div>
          <div className="panel-row">
            <button type="button" className="button-secondary panel-button-sm" disabled={!enabled || busy || !clientId.trim() || !clientSecret.trim()}
              onClick={() => void saveOAuth2()}>
              Save client credentials
            </button>
            <button type="button" className="button-primary panel-button-sm" disabled={!enabled || busy || dirtyOAuth}
              onClick={() => void connectOAuth()}>
              Connect with OAuth
            </button>
            <button type="button" className="button-secondary panel-button-sm" disabled={!enabled || busy || !c?.connected}
              onClick={() => void runHealth()}>
              Check health
            </button>
          </div>
          {dirtyOAuth ? <p className="panel-muted">Save the client credentials before connecting.</p> : null}
        </div>
      ) : authType === 'none' ? (
        <div className="panel-row">
          <span className="panel-muted">No credentials needed for this integration.</span>
          <button type="button" className="button-secondary panel-button-sm" disabled={!enabled || busy || !c?.connected}
            onClick={() => void runHealth()}>
            Check health
          </button>
        </div>
      ) : c ? (
        <p className="panel-muted">Unknown authentication type for this integration.</p>
      ) : null}

      {c?.hint ? (
        <div className="panel-row">
          <button type="button" className="button-quiet panel-button-sm sa-danger" disabled={busy}
            onClick={() => void removeCredentials()}>
            Remove credentials
          </button>
        </div>
      ) : null}
    </div>
  );
}

interface ToolInputSchema {
  type?: string;
  properties?: Record<string, { type?: string }>;
  required?: string[];
}

/** Runs an installed tool package in the sandbox and shows the result. */
function ToolInvokeControls({ install }: { install: Install }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const { selectedProjectId } = useWorkspaceProject();
  const listing = useLoader((r) => getListing(r, install.listing_id), [install.listing_id]);
  const projects = useLoader((r) => listProjects(r), []);
  const [chosenProjectId, setChosenProjectId] = useState<number | null>(null);
  const projectRows = projects.data ?? [];
  const projectId = chosenProjectId !== null && projectRows.some((p) => p.id === chosenProjectId)
    ? chosenProjectId
    : selectedProjectId !== null && (projectRows.length === 0 || projectRows.some((p) => p.id === selectedProjectId))
      ? selectedProjectId
      : projectRows[0]?.id ?? null;
  const [input, setInput] = useState('{}');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sandboxId, setSandboxId] = useState<number | null>(null);
  const [sandbox, setSandbox] = useState<SandboxItem | null>(null);
  const [busy, setBusy] = useState(false);
  const stoppedRef = useRef(false);

  useEffect(() => {
    if (sandboxId === null) return;
    let cancelled = false;
    let timer: number | undefined;
    const tick = async () => {
      try {
        const next = await getSandbox(requestAuthenticated, sandboxId);
        if (cancelled || stoppedRef.current) return;
        setSandbox(next);
        if (['queued', 'starting', 'running'].includes(next.status)) {
          timer = window.setTimeout(() => { void tick(); }, 2000);
        }
      } catch (caught) {
        if (!cancelled) setError(caught instanceof Error ? caught.message : 'Sandbox holatini olib bo\'lmadi.');
      }
    };
    void tick();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [sandboxId, requestAuthenticated]);

  const schema = (listing.data?.content?.input_schema ?? null) as ToolInputSchema | null;
  const properties = schema?.properties ?? {};
  const required = schema?.required ?? [];
  const fieldsSummary = Object.entries(properties)
    .map(([key, definition]) => `${key}${required.includes(key) ? '*' : ''} (${definition?.type ?? 'any'})`)
    .join(', ');

  const invoke = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setNotice(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(input || '{}');
    } catch {
      setError('Kirish noto\'g\'ri JSON.');
      return;
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      setError('Kirish JSON obyekt bo\'lishi kerak.');
      return;
    }
    const values = parsed as Record<string, unknown>;
    for (const field of required) {
      if (!(field in values) || values[field] === undefined || values[field] === null || values[field] === '') {
        setError(`Majburiy maydon yo'q: ${field}`);
        return;
      }
    }
    if (projectId === null) {
      setError('Loyiha tanlanmagan.');
      return;
    }
    setBusy(true);
    stoppedRef.current = false;
    try {
      const result = await invokeInstall(requestAuthenticated, install.id, projectId, values);
      setSandbox(null);
      setSandboxId(result.sandbox_id);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Tool ishga tushmadi.');
    } finally {
      setBusy(false);
    }
  };

  const stop = async () => {
    if (sandboxId === null) return;
    setError(null);
    setNotice(null);
    stoppedRef.current = true;
    setBusy(true);
    try {
      const next = await terminateSandbox(requestAuthenticated, sandboxId);
      setSandbox(next);
      setNotice(`Sandbox #${sandboxId} to'xtatildi.`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Toolni to\'xtatib bo\'lmadi.');
    } finally {
      setBusy(false);
    }
  };

  const active = ['queued', 'starting', 'running'].includes(sandbox?.status ?? '');

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? listing.error} />
      {notice ? <div className="sa-notice" role="status">{notice}</div> : null}
      <p className="panel-muted">Kirish maydonlari: {fieldsSummary || 'yo\'q'}</p>
      <form className="panel-stack" onSubmit={(e) => void invoke(e)}>
        <label className="sa-field-label" htmlFor={`tool-project-${install.id}`}>Loyiha</label>
        <select
          id={`tool-project-${install.id}`}
          className="sa-field-control"
          value={projectId ?? ''}
          onChange={(e) => setChosenProjectId(e.target.value ? Number(e.target.value) : null)}
        >
          {(projects.data ?? []).map((project) => (
            <option key={project.id} value={project.id}>{project.name}</option>
          ))}
        </select>
        <label className="sa-field-label" htmlFor={`tool-input-${install.id}`}>Kirish (JSON)</label>
        <textarea
          id={`tool-input-${install.id}`}
          className="sa-field-control font-mono"
          rows={3}
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        <div className="panel-row">
          <button type="submit" className="button-primary panel-button-sm" disabled={busy}>
            Ishga tushirish
          </button>
          {active && sandboxId !== null ? (
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void stop()}>
              To&apos;xtatish
            </button>
          ) : null}
        </div>
      </form>
      {sandbox ? (
        <div className="panel-stack">
          <div className="panel-row">
            <strong>Sandbox #{sandbox.id}</strong>
            <Badge value={sandbox.status} />
          </div>
          {sandbox.status === 'running' ? <p className="panel-muted">Tool bajarilmoqda; natija avtomatik yangilanadi.</p> : null}
          {sandbox.status === 'failed' || sandbox.status === 'timed_out' ? <p>Tool muvaffaqiyatsiz yakunlandi.</p> : null}
          {sandbox.stdout ? <pre className="sandbox-stdout">{sandbox.stdout}</pre> : null}
          {sandbox.stderr ? <pre className="sandbox-stderr">{sandbox.stderr}</pre> : null}
        </div>
      ) : null}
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
      {i.kind === 'integration' && i.status !== 'suspended' ? (
        <div className="panel-stack">
          <IntegrationControls install={i} />
          <p className="panel-muted">
            <Link href="/integrations">Manage all integrations</Link>
          </p>
        </div>
      ) : null}
      {i.kind === 'tool' && i.status === 'enabled' ? <ToolInvokeControls install={i} /> : null}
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
          onChange={() => { void refresh(); void openListing(() => getListingBySlug(requestAuthenticated, view.listing.slug)); }}
          onInstalled={() => { void refresh(); go({ kind: 'browse' }); }} />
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
              Review &amp; install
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

