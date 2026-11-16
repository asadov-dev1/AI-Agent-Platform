'use client';

import { useState, type ReactElement } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';

import { useAuth } from '@/components/providers/auth-provider';
import { Card, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';
import { ACTION_LABELS, ALL_ACTIONS, decidePairing, describePairing, type ExtensionAction } from '@/lib/api/extension';
import { useAction, useLoader } from '@/lib/use-loader';

/** Approval screen for a browser extension pairing. The user must confirm
 * that the code shown here matches the one in the extension; the extension
 * never sees the account password or session. */
export function ExtensionConnect(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const code = (useSearchParams().get('code') ?? '').trim().toUpperCase();
  const info = useLoader((req) => describePairing(req, code), [code]);
  const [error, setError] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<'approved' | 'denied' | null>(null);
  const [actions, setActions] = useState<ExtensionAction[]>(ALL_ACTIONS.filter((a) => a !== 'ask'));
  const [pageContent, setPageContent] = useState(false);
  const { busy, act } = useAction(setError);
  const toggle = (a: ExtensionAction) => setActions((c) => (c.includes(a) ? c.filter((x) => x !== a) : [...c, a]));
  const decide = (approve: boolean) => act(async () => {
    await decidePairing(r, code, { approve, actions, page_content: pageContent });
    setOutcome(approve ? 'approved' : 'denied');
  });

  return (
    <PanelPage title="Connect a browser extension" description="Approve only a request you started yourself, and only if the code below matches the one shown in the extension.">
      <ErrorNote message={error ?? (code ? info.error : 'No pairing code was provided.')} />
      {outcome ? (
        <Card>
          <p role="status">{outcome === 'approved' ? 'Approved. You can return to the extension — it will finish connecting on its own.' : 'The request was denied.'}</p>
          <Link href="/extension">Manage browser connections</Link>
        </Card>
      ) : null}
      {!outcome && code && info.loading && !info.data ? <Loading /> : null}
      {!outcome && info.data ? (
        <Card title="Connection request">
          <p>Code: <strong className="panel-mono" data-testid="pairing-code">{code}</strong></p>
          <p className="panel-muted">
            {info.data.browser} extension “{info.data.device_name}”{info.data.extension_version ? ` v${info.data.extension_version}` : ''}
            {' '}· requested from {info.data.requested_from_ip ?? 'unknown address'} · expires {formatDate(info.data.expires_at)}
          </p>
          <fieldset disabled={busy}>
            <legend>What the extension may do</legend>
            {ALL_ACTIONS.map((a) => (
              <label key={a} className="panel-row">
                <input type="checkbox" checked={actions.includes(a)} onChange={() => toggle(a)} /> {ACTION_LABELS[a]}
              </label>
            ))}
            <label className="panel-row">
              <input type="checkbox" checked={pageContent} onChange={(e) => setPageContent(e.target.checked)} />
              Allow sending whole-page text (you still preview and approve each page)
            </label>
          </fieldset>
          <p className="panel-muted">
            Selected text is only sent when you choose a right-click action. Passwords, card numbers and keys are filtered out.
            Anything consequential still needs your approval here in the platform. You can change this or revoke access at any time.
          </p>
          <div className="panel-row">
            <button type="button" className="button-primary panel-button-sm" disabled={busy || actions.length === 0} onClick={() => void decide(true)}>Approve</button>
            <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void decide(false)}>Deny</button>
          </div>
        </Card>
      ) : null}
    </PanelPage>
  );
}
