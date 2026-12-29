'use client';

import { useEffect, useRef, useState, type ReactElement } from 'react';

import Link from 'next/link';

import { useAuth } from '@/components/providers/auth-provider';
import { Card, ErrorNote, Loading, PanelPage } from '@/components/ui/panel';
import { oauthCallback } from '@/lib/api/marketplace';
import { integrations as it } from '@/lib/i18n';

const PENDING_OAUTH_KEY = 'pending_oauth_install_id';

type Phase = 'processing' | 'success' | 'error';

/** Finishes the OAuth 2.0 authorisation-code flow started on /integrations.
 * The state is verified and exchanged server-side; this page only hands the
 * provider's code and state back to the API with the same redirect_uri. */
export function IntegrationOAuthCallback(): ReactElement {
  const { status, isAuthenticated, requestAuthenticated } = useAuth();
  const [phase, setPhase] = useState<Phase>('processing');
  const [message, setMessage] = useState<string | null>(null);
  const startedRef = useRef(false);

  useEffect(() => {
    if (status === 'loading') return;
    if (startedRef.current) return;
    startedRef.current = true;

    const clearPending = () => sessionStorage.removeItem(PENDING_OAUTH_KEY);

    void (async () => {
      if (!isAuthenticated) {
        clearPending();
        setPhase('error');
        setMessage(it.oauthLoginRequired);
        return;
      }

      const params = new URLSearchParams(window.location.search);
      const providerError = params.get('error');
      if (providerError) {
        clearPending();
        setPhase('error');
        setMessage(params.get('error_description') || it.oauthProviderDenied(providerError));
        return;
      }

      const code = params.get('code');
      const state = params.get('state');
      const rawInstallId = sessionStorage.getItem(PENDING_OAUTH_KEY);
      const installId = rawInstallId ? Number(rawInstallId) : NaN;

      if (!code || !state) {
        setPhase('error');
        setMessage(it.oauthMissingParams);
        return;
      }
      if (!Number.isInteger(installId) || installId < 1) {
        setPhase('error');
        setMessage(it.oauthSessionMissing);
        return;
      }

      const redirectUri = `${window.location.origin}/integrations/callback`;
      try {
        await oauthCallback(requestAuthenticated, installId, code, state, redirectUri);
        clearPending();
        setPhase('success');
        setMessage(it.oauthSuccess);
        window.history.replaceState(null, '', window.location.pathname);
      } catch (e) {
        clearPending();
        setPhase('error');
        setMessage(e instanceof Error ? e.message : it.oauthFailed);
      }
    })();
  }, [status, isAuthenticated, requestAuthenticated]);

  return (
    <PanelPage title={it.oauthTitle} description={it.oauthDescription}>
      <Card title={it.oauthCard}>
        {phase === 'processing' ? <Loading what={it.processing} /> : null}
        {phase === 'error' ? <ErrorNote message={message ?? it.oauthFailed} /> : null}
        {phase === 'success' ? <div className="sa-notice" role="status">{message}</div> : null}
        <div className="panel-row" style={{ marginTop: '0.75rem' }}>
          <Link className="button-secondary panel-button-sm" href="/integrations">{it.back}</Link>
        </div>
      </Card>
    </PanelPage>
  );
}
