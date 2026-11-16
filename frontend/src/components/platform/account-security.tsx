'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  getMfaStatus, listAuthSessions, mfaDisable, mfaEnable, mfaRecoveryCodes, mfaSetup, revokeAllAuthSessions,
  revokeAuthSession,
} from '@/lib/api/organizations';
import { useAction, useLoader } from '@/lib/use-loader';

/** Multi-factor authentication and active sessions for the signed-in account. */
export function AccountSecurity(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const mfa = useLoader((req) => getMfaStatus(req));
  const sessions = useLoader((req) => listAuthSessions(req));
  const { busy, act } = useAction(setError);

  const begin = async () => {
    setError(null);
    await act(async () => { setSetup(await mfaSetup(r)); });
  };
  const confirm = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(async () => { setCodes((await mfaEnable(r, code.trim())).recovery_codes); })) {
      setSetup(null); setCode(''); await mfa.reload();
    }
  };
  const disable = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => mfaDisable(r, password, code.trim()))) { setPassword(''); setCode(''); await mfa.reload(); }
  };
  const regenerate = async () => {
    setError(null);
    await act(async () => { setCodes((await mfaRecoveryCodes(r, code.trim())).recovery_codes); setCode(''); await mfa.reload(); });
  };

  const status = mfa.data;
  return (
    <Card title="Account security">
      <ErrorNote message={error ?? mfa.error} />
      {mfa.loading && !status ? <Loading /> : null}
      {status ? (
        <div className="panel-stack">
          <div className="panel-row">
            <strong>Multi-factor authentication</strong>
            <Badge value={status.enabled ? 'enabled' : status.pending_setup ? 'pending' : 'off'} />
            {status.required_by_organization ? <span className="panel-muted">Required by an organization you belong to.</span> : null}
          </div>

          {!status.enabled && !setup ? (
            <div><button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void begin()}>Set up authenticator app</button></div>
          ) : null}

          {setup ? (
            <form onSubmit={(e) => void confirm(e)} className="panel-stack" aria-label="Confirm authenticator setup">
              <p className="panel-muted">Add this key to an authenticator app (Google Authenticator, 1Password, Authy…), then enter the 6-digit code it shows.</p>
              <code className="panel-mono" data-testid="mfa-secret">{setup.secret}</code>
              <a className="text-link" href={setup.otpauth_uri}>Open in authenticator app</a>
              <label className="auth-label" htmlFor="mfa-confirm-code">Verification code</label>
              <input id="mfa-confirm-code" className="field-control" inputMode="numeric" autoComplete="one-time-code" maxLength={8} value={code} onChange={(e) => setCode(e.target.value)} required />
              <div className="panel-row"><button type="submit" className="button-primary panel-button-sm" disabled={busy}>Enable</button></div>
            </form>
          ) : null}

          {status.enabled ? (
            <form onSubmit={(e) => void disable(e)} className="panel-stack" aria-label="Manage multi-factor authentication">
              <p className="panel-muted">{status.recovery_codes_remaining} recovery codes remaining.</p>
              <label className="auth-label" htmlFor="mfa-manage-code">Current verification code</label>
              <input id="mfa-manage-code" className="field-control" inputMode="numeric" maxLength={32} value={code} onChange={(e) => setCode(e.target.value)} required />
              <label className="auth-label" htmlFor="mfa-manage-password">Password (to turn off)</label>
              <input id="mfa-manage-password" className="field-control" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
              <div className="panel-row">
                <button type="button" className="button-secondary panel-button-sm" disabled={busy || !code} onClick={() => void regenerate()}>New recovery codes</button>
                <button type="submit" className="button-secondary panel-button-sm" disabled={busy || !password || !code}>Turn off</button>
              </div>
            </form>
          ) : null}

          {codes ? (
            <div className="panel-card" role="status">
              <strong>Recovery codes</strong>
              <p className="panel-muted">Each works once if you lose your authenticator. Store them safely; they are not shown again.</p>
              <pre className="panel-pre" data-testid="recovery-codes">{codes.join('\n')}</pre>
              <button type="button" className="button-quiet panel-button-sm" onClick={() => setCodes(null)}>I have saved them</button>
            </div>
          ) : null}
        </div>
      ) : null}

      <h3 className="panel-card-title">Active sessions</h3>
      <ErrorNote message={sessions.error} />
      {sessions.data && sessions.data.length === 0 ? <Empty>No active sessions.</Empty> : null}
      {sessions.data && sessions.data.length > 0 ? (
        <div className="table-scroll"><table className="data-table">
          <thead><tr><th>Started</th><th>Last active</th><th>Device</th><th /></tr></thead>
          <tbody>
            {sessions.data.map((s) => (
              <tr key={s.session_id}>
                <td>{formatDate(s.started_at)}</td><td>{formatDate(s.last_active_at)}</td><td>{s.device_id ?? 'Browser / API'}</td>
                <td><button type="button" className="button-secondary panel-button-sm" disabled={busy}
                  onClick={() => void act(() => revokeAuthSession(r, s.session_id)).then(() => sessions.reload())}>Sign out</button></td>
              </tr>
            ))}
          </tbody>
        </table></div>
      ) : null}
      {sessions.data && sessions.data.length > 0 ? (
        <div><button type="button" className="button-secondary panel-button-sm" disabled={busy}
          onClick={() => void act(() => revokeAllAuthSessions(r)).then(() => sessions.reload())}>Sign out everywhere</button>
          <p className="panel-muted">Ends every refresh session. Access tokens already issued lapse at their normal expiry.</p></div>
      ) : null}
    </Card>
  );
}
