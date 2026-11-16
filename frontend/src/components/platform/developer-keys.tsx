'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  createKey, getKeyUsage, listKeys, listScopes, revokeKey, rotateKey,
  type ApiKey, type ApiKeyCreated, type KeyUsageDay,
} from '@/lib/api/developer';
import { useAction, useLoader } from '@/lib/use-loader';

/** The one place a plaintext key is ever shown. */
export function SecretReveal({ label, secret, onDismiss }: { label: string; secret: string; onDismiss: () => void }): ReactElement {
  const [copied, setCopied] = useState(false);
  return (
    <div className="panel-card" role="status" aria-live="polite">
      <strong>{label}</strong>
      <p className="panel-muted">Copy it now. For your security it is not stored in a readable form and cannot be shown again.</p>
      <code className="panel-mono" data-testid="revealed-secret">{secret}</code>
      <div className="panel-row">
        <button type="button" className="button-secondary panel-button-sm"
          onClick={() => { void navigator.clipboard?.writeText(secret).then(() => setCopied(true)); }}>
          {copied ? 'Copied' : 'Copy'}
        </button>
        <button type="button" className="button-quiet panel-button-sm" onClick={onDismiss}>I have saved it</button>
      </div>
    </div>
  );
}

function KeyUsage({ keyId }: { keyId: number }): ReactElement {
  const usage = useLoader((r) => getKeyUsage(r, keyId), [keyId]);
  if (usage.loading && !usage.data) return <Loading />;
  const days: KeyUsageDay[] = usage.data?.days ?? [];
  const max = Math.max(1, ...days.map((d) => d.requests));
  return (
    <div>
      <ErrorNote message={usage.error} />
      <div className="panel-row" role="img" aria-label={`Requests per day, last ${days.length} days`} style={{ alignItems: 'flex-end', gap: 3 }}>
        {days.map((d) => (
          <span key={d.date} title={`${d.date}: ${d.requests} requests, ${d.denied} denied, ${d.rate_limited} rate limited`}
            style={{ display: 'inline-block', width: 14, height: 4 + Math.round((d.requests / max) * 44), background: 'var(--accent)', borderRadius: 2 }} />
        ))}
      </div>
      <p className="panel-muted">
        Last {days.length} days: {days.reduce((n, d) => n + d.requests, 0)} requests ·{' '}
        {days.reduce((n, d) => n + d.denied, 0)} denied · {days.reduce((n, d) => n + d.rate_limited, 0)} rate limited.
        Request counters are live operational data and may reset; the audit log is the permanent record.
      </p>
    </div>
  );
}

export function DeveloperKeys(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [reveal, setReveal] = useState<{ label: string; secret: string } | null>(null);
  const [usageFor, setUsageFor] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [chosen, setChosen] = useState<string[]>([]);
  const [expires, setExpires] = useState('90');
  const [rate, setRate] = useState('');
  const keys = useLoader((r) => listKeys(r));
  const scopes = useLoader((r) => listScopes(r));
  const { busy, act } = useAction(setError);

  const toggle = (scope: string) => setChosen((c) => (c.includes(scope) ? c.filter((s) => s !== scope) : [...c, scope]));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (!name.trim() || chosen.length === 0) { setError('Give the key a name and choose at least one scope.'); return; }
    let created: ApiKeyCreated | null = null;
    const ok = await act(async () => {
      created = await createKey(requestAuthenticated, {
        name: name.trim(), scopes: chosen,
        ...(expires ? { expires_in_days: Number(expires) } : {}), ...(rate ? { rate_limit_per_minute: Number(rate) } : {}),
      });
    });
    if (ok && created) {
      setReveal({ label: `New API key “${(created as ApiKeyCreated).name}”`, secret: (created as ApiKeyCreated).key });
      setName(''); setChosen([]); setRate('');
      await keys.reload();
    }
  };

  const rotate = async (k: ApiKey) => {
    if (!window.confirm(`Rotate “${k.name}”? A new key is issued; the old one keeps working for a grace period so you can switch over.`)) return;
    let result: Awaited<ReturnType<typeof rotateKey>> | null = null;
    if (await act(async () => { result = await rotateKey(requestAuthenticated, k.id); }) && result) {
      setReveal({ label: `Rotated key “${k.name}”`, secret: (result as Awaited<ReturnType<typeof rotateKey>>).new_key.key });
      await keys.reload();
    }
  };

  const revoke = async (k: ApiKey) => {
    if (!window.confirm(`Revoke “${k.name}” (${k.key_prefix}…)? Anything using it stops working immediately.`)) return;
    if (await act(() => revokeKey(requestAuthenticated, k.id))) await keys.reload();
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? keys.error} />
      {reveal ? <SecretReveal label={reveal.label} secret={reveal.secret} onDismiss={() => setReveal(null)} /> : null}
      <Card title="Create an API key">
        <form className="panel-stack" onSubmit={(e) => void submit(e)}>
          <label className="field-label" htmlFor="key-name">Name</label>
          <input id="key-name" className="field-control" value={name} maxLength={80} onChange={(e) => setName(e.target.value)} placeholder="e.g. CI pipeline" />
          <fieldset className="panel-stack">
            <legend className="field-label">Scopes (grant only what the integration needs)</legend>
            {scopes.data?.map((s) => (
              <label key={s.scope} className="panel-row">
                <input type="checkbox" checked={chosen.includes(s.scope)} onChange={() => toggle(s.scope)} />
                <code>{s.scope}</code> <span className="panel-muted">{s.description}</span>
              </label>
            ))}
          </fieldset>
          <div className="panel-row">
            <div>
              <label className="field-label" htmlFor="key-expires">Expires in (days)</label>
              <input id="key-expires" className="field-control" type="number" min={1} max={3650} value={expires} onChange={(e) => setExpires(e.target.value)} />
            </div>
            <div>
              <label className="field-label" htmlFor="key-rate">Rate limit (requests/minute, optional)</label>
              <input id="key-rate" className="field-control" type="number" min={1} value={rate} onChange={(e) => setRate(e.target.value)} />
            </div>
          </div>
          <div><button type="submit" className="button-primary panel-button-sm" disabled={busy}>Create key</button></div>
        </form>
      </Card>
      <Card title="Your API keys">
        {keys.loading && !keys.data ? <Loading /> : null}
        {keys.data && keys.data.length === 0 ? <Empty>No API keys yet.</Empty> : null}
        {keys.data?.map((k) => (
          <div key={k.id} className="panel-stack">
            <div className="panel-row">
              <strong>{k.name}</strong> <code className="panel-mono">{k.key_prefix}…</code> <Badge value={k.status} />
              <span className="panel-muted">{k.rate_limit_per_minute}/min · expires {formatDate(k.expires_at)} · last used {formatDate(k.last_used_at)}</span>
            </div>
            <div className="panel-muted">Scopes: {k.scopes.join(', ') || 'none'}</div>
            <div className="panel-row">
              <button type="button" className="button-secondary panel-button-sm" onClick={() => setUsageFor(usageFor === k.id ? null : k.id)} aria-expanded={usageFor === k.id}>Usage</button>
              {k.status === 'active' ? (
                <>
                  <button type="button" className="button-secondary panel-button-sm" onClick={() => void rotate(k)} disabled={busy}>Rotate</button>
                  <button type="button" className="button-quiet panel-button-sm" onClick={() => void revoke(k)} disabled={busy}>Revoke</button>
                </>
              ) : null}
            </div>
            {usageFor === k.id ? <KeyUsage keyId={k.id} /> : null}
          </div>
        ))}
      </Card>
    </div>
  );
}
