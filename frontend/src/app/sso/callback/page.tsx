'use client';

import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useRef, useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';

function Callback(): ReactElement {
  const router = useRouter();
  const params = useSearchParams();
  const { ssoLogin } = useAuth();
  const [failure, setFailure] = useState<string | null>(null);
  const started = useRef(false);
  const code = params.get('code');
  const state = params.get('state');
  // Missing parameters are derived during render, not set from an effect.
  const missing = !code || !state ? (params.get('error_description') ?? 'The identity provider did not return a sign-in code.') : null;
  const error = missing ?? failure;

  useEffect(() => {
    if (started.current || !code || !state) return;
    started.current = true;
    // The code is single-use and bound to this redirect URI.
    void ssoLogin({ code, state, redirect_uri: `${window.location.origin}/sso/callback` })
      .then(() => router.replace('/chat'))
      .catch((caught: unknown) => setFailure(caught instanceof Error ? caught.message : 'Single sign-on failed.'));
  }, [code, state, router, ssoLogin]);

  return (
    <main className="auth-screen">
      <div className="auth-container">
        {error ? <div className="auth-error" role="alert">{error} <a className="text-link" href="/login">Back to sign in</a></div>
          : <div className="loading-state" role="status">Completing sign-in…</div>}
      </div>
    </main>
  );
}

export default function SsoCallbackPage(): ReactElement {
  return <Suspense fallback={<div className="loading-state" role="status">Completing sign-in…</div>}><Callback /></Suspense>;
}
