'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { changePassword, getMe } from '@/lib/api/platform';
import type { Me } from '@/types/platform';

/** Change password. Required after a forced reset and on the first
 * super-admin sign-in; the API refuses other calls until it is done. */
export default function ChangePasswordPage(): ReactElement {
  const router = useRouter();
  const { status, isAuthenticated, requestAuthenticated, logout } = useAuth();
  const [me, setMe] = useState<Me | null>(null);
  const [form, setForm] = useState({ current: '', next: '', confirm: '' });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (status === 'unauthenticated') router.replace('/login');
    if (isAuthenticated) void getMe(requestAuthenticated).then(setMe).catch(() => undefined);
  }, [status, isAuthenticated, requestAuthenticated, router]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (form.next.length < 12) return setError('Use at least 12 characters.');
    if (form.next !== form.confirm) return setError('The new passwords do not match.');
    setBusy(true);
    try {
      await changePassword(requestAuthenticated, form.current, form.next);
      router.replace(me?.role === 'superadmin' ? '/super-admin' : '/chat');
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'The password could not be changed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <main>
      <section className="panel-card" style={{ maxWidth: 440, margin: '10vh auto', display: 'grid', gap: '1rem' }} aria-labelledby="pw-title">
        <h1 id="pw-title" className="panel-title">Change your password</h1>
        {me?.must_change_password ? (
          <p className="state-error" role="status">For your security, choose a new password before continuing.</p>
        ) : <p className="panel-muted">Other sessions of your account will be signed out.</p>}
        <form onSubmit={submit} style={{ display: 'grid', gap: '.75rem' }}>
          <label className="field-label">Current password<input className="field-control" type="password" autoComplete="current-password" required value={form.current} onChange={(e) => setForm({ ...form, current: e.target.value })} /></label>
          <label className="field-label">New password (12+ characters)<input className="field-control" type="password" autoComplete="new-password" required minLength={12} maxLength={128} value={form.next} onChange={(e) => setForm({ ...form, next: e.target.value })} /></label>
          <label className="field-label">Repeat new password<input className="field-control" type="password" autoComplete="new-password" required value={form.confirm} onChange={(e) => setForm({ ...form, confirm: e.target.value })} /></label>
          {error ? <div className="state-error" role="alert">{error}</div> : null}
          <button className="button-primary" type="submit" disabled={busy}>{busy ? 'Saving…' : 'Change password'}</button>
        </form>
        <div style={{ display: 'flex', justifyContent: 'space-between' }}>
          {me?.must_change_password ? <span /> : <Link href="/settings">Back to settings</Link>}
          <button type="button" className="button-secondary" onClick={() => void logout()}>Sign out</button>
        </div>
      </section>
    </main>
  );
}
