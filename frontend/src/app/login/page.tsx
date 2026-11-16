'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState, type FormEvent, type ReactElement } from 'react';

import { AuthForm } from '@/components/ui/auth-form';
import { ApiClientError } from '@/lib/api/client';
import { startSso } from '@/lib/api/auth';
import { useAuth } from '@/components/providers/auth-provider';

export default function LoginPage(): ReactElement {
  const router = useRouter();
  const { isAuthenticated, login } = useAuth();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [mfaRequired, setMfaRequired] = useState(false);
  const [ssoSlug, setSsoSlug] = useState('');

  useEffect(() => {
    if (isAuthenticated) {
      router.replace('/chat');
    }
  }, [isAuthenticated, router]);

  const handleSsoStart = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);
    try {
      const { authorization_url } = await startSso(ssoSlug, `${window.location.origin}/sso/callback`);
      window.location.assign(authorization_url);
    } catch (caughtError) {
      setError(caughtError instanceof Error ? caughtError.message : 'Single sign-on is unavailable.');
    }
  };

  const handleSubmit = async (values: { username: string; password: string; mfaCode?: string }) => {
    setLoading(true);
    setError(null);

    try {
      await login({ username: values.username, password: values.password, ...(values.mfaCode ? { mfa_code: values.mfaCode } : {}) });
      router.push('/chat');
    } catch (caughtError) {
      if (caughtError instanceof ApiClientError && caughtError.code === 'mfa_code_required') {
        setMfaRequired(true);
        setError('Enter the verification code from your authenticator app (or a recovery code).');
        return;
      }
      const message = caughtError instanceof Error ? caughtError.message : 'Unable to sign in.';
      setError(message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="auth-screen">
      <div className="auth-container">
        <AuthForm mode="login" loading={loading} error={error} onSubmit={handleSubmit} mfaRequired={mfaRequired} />

        <form className="auth-footer" onSubmit={handleSsoStart} aria-label="Single sign-on">
          <label className="auth-label" htmlFor="sso-slug">Organization single sign-on</label>
          <input id="sso-slug" className="field-control" placeholder="organization-slug" value={ssoSlug}
            onChange={(event) => setSsoSlug(event.target.value)} maxLength={48} required />
          <button type="submit" className="button-secondary">Continue with SSO</button>
        </form>

        <p className="auth-footer">
          Need an account?{' '}
          <Link href="/register" className="text-link">
            Create one
          </Link>
        </p>
      </div>
    </main>
  );
}
