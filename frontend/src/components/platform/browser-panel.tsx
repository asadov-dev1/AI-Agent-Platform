'use client';

import { useEffect, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage, tabListKeys } from '@/components/ui/panel';
import {
  cancelBrowserAction, closeBrowserSession, createBrowserSession, fetchScreenshot, getBrowserStatus,
  listBrowserActions, listBrowserSessions, runBrowserSteps,
} from '@/lib/api/browser';
import { useAction, useLoader } from '@/lib/use-loader';
import type { BrowserAction, BrowserElement, BrowserSession, BrowserStepInput } from '@/types/browser';

const OPEN = new Set(['queued', 'running']);
const CONFIRM_PREFIX = 'Confirmation required';

function Screenshot({ action }: { action: BrowserAction }): ReactElement | null {
  const { getAccessToken } = useAuth();
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let url: string | null = null;
    let cancelled = false;
    if (action.has_screenshot && !OPEN.has(action.status)) {
      void fetchScreenshot(action.id, getAccessToken()).then((made) => {
        if (cancelled) { if (made) URL.revokeObjectURL(made); return; }
        url = made; setSrc(made);
      });
    }
    return () => { cancelled = true; if (url) URL.revokeObjectURL(url); };
  }, [action.id, action.has_screenshot, action.status, getAccessToken]);
  // eslint-disable-next-line @next/next/no-img-element
  return src ? <img src={src} alt={`Screenshot after action ${action.id}: ${action.title ?? action.url ?? ''}`} className="browser-shot" /> : null;
}

function ElementRow({ el, onStep, disabled }: { el: BrowserElement; onStep: (s: BrowserStepInput) => void; disabled: boolean }): ReactElement {
  const [text, setText] = useState('');
  const label = el.text || el.label || el.placeholder || el.name || el.tag;
  const typeable = el.tag === 'input' || el.tag === 'textarea';
  return (
    <li className="browser-element">
      <code>{el.ref}</code> <span>{el.tag}{el.type ? `/${el.type}` : ''} “{label.slice(0, 70)}”</span>
      {el.is_submit ? <span className="panel-muted"> · submits{el.form_method ? ` (${el.form_method.toUpperCase()})` : ''}</span> : null}
      {typeable ? (
        <>
          <input aria-label={`Text for ${label}`} value={text} onChange={(e) => setText(e.target.value)} type={el.type === 'password' ? 'password' : 'text'} />
          <button type="button" disabled={disabled || !text} onClick={() => onStep({ action: 'fill', ref: el.ref, text })}>Fill</button>
        </>
      ) : <button type="button" disabled={disabled} onClick={() => onStep({ action: 'click', ref: el.ref })}>Click</button>}
    </li>
  );
}

function SessionView({ session, onClosed }: { session: BrowserSession; onClosed: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [url, setUrl] = useState('');
  const [pending, setPending] = useState<BrowserStepInput[] | null>(null);
  const { busy, act } = useAction(setError);
  const actions = useLoader((req) => listBrowserActions(req, session.id), [session.id], 3000);
  const latest = actions.data?.[0] ?? null;
  const running = latest !== null && OPEN.has(latest.status);
  const [detail, setDetail] = useState<BrowserAction | null>(null);

  useEffect(() => {
    let live = true;
    if (latest && !OPEN.has(latest.status)) {
      void r<BrowserAction>(`/api/v1/browser/actions/${latest.id}`, { method: 'GET' }).then((d) => { if (live) setDetail(d); }).catch(() => undefined);
    }
    return () => { live = false; };
  }, [latest?.id, latest?.status, r]); // eslint-disable-line react-hooks/exhaustive-deps

  const send = async (steps: BrowserStepInput[], confirmed = false): Promise<void> => {
    setError(null);
    try {
      await runBrowserSteps(r, session.id, steps, confirmed);
      setPending(null);
      await actions.reload();
    } catch (caught) {
      const message = caught instanceof Error ? caught.message : 'The action failed.';
      if (message.startsWith(CONFIRM_PREFIX)) setPending(steps); else setError(message);
    }
  };

  const onGo = (event: FormEvent): void => { event.preventDefault(); if (url.trim()) void send([{ action: 'navigate', url: url.trim() }]); };
  const live = detail && latest && detail.id === latest.id ? detail : null;

  return (
    <Card title={`${session.name} — ${session.current_url ?? 'no page yet'}`} actions={
      <button type="button" disabled={busy} onClick={() => void act(async () => { await closeBrowserSession(r, session.id); onClosed(); })}>Close session</button>
    }>
      <ErrorNote message={error ?? actions.error} />
      <form onSubmit={onGo} className="browser-go">
        <label>Address <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com" inputMode="url" maxLength={2000} /></label>
        <button type="submit" disabled={busy || running || !url.trim()}>Go</button>
        {session.allowed_domains.length ? <span className="panel-muted">Allowed: {session.allowed_domains.join(', ')}</span> : null}
      </form>
      {pending ? (
        <div className="state-warning" role="alertdialog" aria-label="Confirm sensitive action">
          <p>This includes a sensitive action (a form submission, purchase, account change or message). Run it?</p>
          <button type="button" className="button-primary" onClick={() => void send(pending, true)}>Confirm and run</button>{' '}
          <button type="button" onClick={() => setPending(null)}>Cancel</button>
        </div>
      ) : null}
      {running && latest ? (
        <div role="status">Running in the isolated browser… <button type="button" onClick={() => void act(async () => { await cancelBrowserAction(r, latest.id); await actions.reload(); })}>Cancel</button></div>
      ) : null}
      {latest ? <Screenshot action={latest} /> : null}
      {live?.violations.length ? <ErrorNote message={`Blocked by security policy: ${live.violations.join('; ')}`} /> : null}
      {live?.elements?.length ? (
        <>
          <h3>Page controls</h3>
          <ul className="browser-elements">{live.elements.slice(0, 60).map((el) => <ElementRow key={el.ref} el={el} disabled={busy || running} onStep={(s) => void send([s])} />)}</ul>
        </>
      ) : null}
      {live?.page_text ? <details><summary>Page text</summary><pre className="terminal-output">{live.page_text}</pre></details> : null}
      <h3>History</h3>
      {actions.loading && !actions.data ? <Loading /> : (actions.data ?? []).length === 0 ? <Empty>No actions yet. Enter an address to start.</Empty> : (
        <ul className="browser-history">
          {(actions.data ?? []).map((a) => (
            <li key={a.id}>
              <Badge value={a.status} /> <span>{a.steps.map((s) => String(s.action)).join(' → ')}</span>
              <span className="panel-muted"> · {a.requested_by === 'user' ? 'you' : a.requested_by}{a.sensitive_category ? ` · sensitive: ${a.sensitive_category}` : ''} · {formatDate(a.created_at)}</span>
              {a.error ? <div className="panel-muted">{a.error_code}: {a.error}</div> : null}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export function BrowserPanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const { selectedProjectId } = useWorkspaceProject();
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [domains, setDomains] = useState('');
  const [selected, setSelected] = useState<number | null>(null);
  const { busy, act } = useAction(setError);
  const status = useLoader((req) => getBrowserStatus(req));
  const sessions = useLoader((req) => listBrowserSessions(req));
  const active = (sessions.data ?? []).filter((s) => s.status === 'active' && s.scope_key === null);
  const current = active.find((s) => s.id === selected) ?? active[0] ?? null;

  const create = (event: FormEvent): void => {
    event.preventDefault();
    if (selectedProjectId === null) { setError('Select a project first.'); return; }
    void act(async () => {
      const made = await createBrowserSession(r, {
        project_id: selectedProjectId, name: name.trim() || 'Browser session',
        allowed_domains: domains.split(',').map((d) => d.trim()).filter(Boolean),
      });
      setSelected(made.id); setName(''); setDomains('');
      await sessions.reload();
    });
  };

  return (
    <PanelPage title="Browser" description="An isolated, policy-restricted browser. Sessions keep their cookies encrypted; sensitive actions need your confirmation.">
      <ErrorNote message={error ?? status.error ?? sessions.error} />
      {status.data && !status.data.enabled ? <Empty>Browser automation is not enabled on this deployment (BROWSER_ENABLED and BROWSER_NETWORK).</Empty> : (
        <>
          <Card title="New session">
            <form onSubmit={create} className="browser-go">
              <label>Name <input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} /></label>
              <label>Allowed domains (optional, comma separated) <input value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="example.com, docs.example.com" /></label>
              <button type="submit" className="button-primary" disabled={busy || selectedProjectId === null}>Open session</button>
            </form>
            {selectedProjectId === null ? <p className="panel-muted">Choose a project in the sidebar to open a session.</p> : null}
          </Card>
          {sessions.loading && !sessions.data ? <Loading /> : active.length === 0 ? <Empty>No open sessions.</Empty> : (
            <>
              <div role="tablist" onKeyDown={tabListKeys} aria-label="Browser sessions">
                {active.map((s) => (
                  <button key={s.id} role="tab" type="button" aria-selected={current?.id === s.id} onClick={() => setSelected(s.id)}>{s.name}</button>
                ))}
              </div>
              {current ? <SessionView key={current.id} session={current} onClosed={() => { setSelected(null); void sessions.reload(); }} /> : null}
            </>
          )}
        </>
      )}
    </PanelPage>
  );
}
