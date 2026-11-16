'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { SecretReveal } from '@/components/platform/developer-keys';
import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  createWebhook, deleteWebhook, listDeliveries, listWebhookEvents, listWebhooks, redeliver,
  rotateWebhookSecret, testWebhook, updateWebhook, type Webhook,
} from '@/lib/api/developer';
import { useAction, useLoader } from '@/lib/use-loader';

function Deliveries({ webhook }: { webhook: Webhook }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState('');
  const rows = useLoader((r) => listDeliveries(r, webhook.id, status || undefined), [webhook.id, status], 5000);
  const { busy, act } = useAction(setError);
  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? rows.error} />
      <div className="panel-row">
        <label className="field-label" htmlFor={`dl-status-${webhook.id}`}>Show</label>
        <select id={`dl-status-${webhook.id}`} className="field-control" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">all deliveries</option><option value="pending">pending</option>
          <option value="succeeded">succeeded</option><option value="failed">failed (retries exhausted)</option>
        </select>
      </div>
      {rows.data && rows.data.length === 0 ? <Empty>No deliveries yet. Send a test event.</Empty> : null}
      {rows.data && rows.data.length > 0 ? (
        <div className="table-scroll">
          <table className="data-table">
            <thead><tr><th>Event</th><th>Status</th><th>Attempts</th><th>HTTP</th><th>When</th><th /></tr></thead>
            <tbody>
              {rows.data.map((d) => (
                <tr key={d.id}>
                  <td><code>{d.event_type}</code><div className="panel-muted panel-mono">{d.event_id}</div></td>
                  <td><Badge value={d.status} />{d.status === 'pending' && d.attempts > 0 ? <div className="panel-muted">retry {formatDate(d.next_attempt_at)}</div> : null}</td>
                  <td>{d.attempts}</td>
                  <td>{d.last_status_code ?? '—'}{d.last_error ? <div className="panel-muted">{d.last_error}</div> : null}</td>
                  <td>{formatDate(d.delivered_at ?? d.created_at)}</td>
                  <td>{d.status !== 'pending' ? (
                    <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                      onClick={() => void act(() => redeliver(requestAuthenticated, webhook.id, d.id)).then(() => rows.reload())}>Redeliver</button>
                  ) : null}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

export function DeveloperWebhooks(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [reveal, setReveal] = useState<{ label: string; secret: string } | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [url, setUrl] = useState('');
  const [description, setDescription] = useState('');
  const [chosen, setChosen] = useState<string[]>([]);
  const hooks = useLoader((r) => listWebhooks(r));
  const events = useLoader((r) => listWebhookEvents(r));
  const { busy, act } = useAction(setError);

  const toggle = (t: string) => setChosen((c) => (c.includes(t) ? c.filter((x) => x !== t) : [...c, t]));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (chosen.length === 0) { setError('Choose at least one event.'); return; }
    let created: Awaited<ReturnType<typeof createWebhook>> | null = null;
    if (await act(async () => { created = await createWebhook(requestAuthenticated, { url: url.trim(), event_types: chosen, description }); }) && created) {
      setReveal({ label: 'Signing secret for the new endpoint', secret: (created as Awaited<ReturnType<typeof createWebhook>>).secret });
      setUrl(''); setDescription(''); setChosen([]);
      await hooks.reload();
    }
  };

  const rotate = async (w: Webhook) => {
    if (!window.confirm('Rotate the signing secret? Deliveries are signed with the new secret immediately; update your receiver.')) return;
    let out: Awaited<ReturnType<typeof rotateWebhookSecret>> | null = null;
    if (await act(async () => { out = await rotateWebhookSecret(requestAuthenticated, w.id); }) && out) {
      setReveal({ label: 'New signing secret', secret: (out as Awaited<ReturnType<typeof rotateWebhookSecret>>).secret });
      await hooks.reload();
    }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? hooks.error} />
      {reveal ? <SecretReveal label={reveal.label} secret={reveal.secret} onDismiss={() => setReveal(null)} /> : null}
      <Card title="Add an endpoint">
        <form className="panel-stack" onSubmit={(e) => void submit(e)}>
          <label className="field-label" htmlFor="wh-url">HTTPS URL</label>
          <input id="wh-url" className="field-control" type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/hooks/aiagent" />
          <label className="field-label" htmlFor="wh-desc">Description (optional)</label>
          <input id="wh-desc" className="field-control" value={description} maxLength={200} onChange={(e) => setDescription(e.target.value)} />
          <fieldset className="panel-stack">
            <legend className="field-label">Events</legend>
            <label className="panel-row"><input type="checkbox" checked={chosen.includes('*')} onChange={() => toggle('*')} /> <code>*</code> <span className="panel-muted">Everything, including events added later</span></label>
            {events.data?.map((e) => (
              <label key={e.type} className="panel-row">
                <input type="checkbox" checked={chosen.includes(e.type)} onChange={() => toggle(e.type)} />
                <code>{e.type}</code> <span className="panel-muted">{e.description}</span>
              </label>
            ))}
          </fieldset>
          <p className="panel-muted">Only public HTTPS hosts are accepted. Each delivery is signed (HMAC-SHA256) and retried with backoff; de-duplicate on the <code>X-Webhook-Id</code> header.</p>
          <div><button type="submit" className="button-primary panel-button-sm" disabled={busy}>Add endpoint</button></div>
        </form>
      </Card>
      <Card title="Endpoints">
        {hooks.loading && !hooks.data ? <Loading /> : null}
        {hooks.data && hooks.data.length === 0 ? <Empty>No webhook endpoints yet.</Empty> : null}
        {hooks.data?.map((w) => (
          <div key={w.id} className="panel-stack">
            <div className="panel-row">
              <strong className="panel-mono">{w.url}</strong> <Badge value={w.is_active ? 'active' : 'disabled'} />
              <span className="panel-muted">secret {w.secret_hint}</span>
            </div>
            <div className="panel-muted">
              {w.description ? `${w.description} · ` : ''}Events: {w.event_types.join(', ')}
              {w.disabled_reason ? ` · ${w.disabled_reason}` : ''}
            </div>
            <div className="panel-row">
              <button type="button" className="button-secondary panel-button-sm" onClick={() => setOpen(open === w.id ? null : w.id)} aria-expanded={open === w.id}>Deliveries</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy || !w.is_active}
                onClick={() => void act(() => testWebhook(requestAuthenticated, w.id)).then(() => setOpen(w.id))}>Send test event</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                onClick={() => void act(() => updateWebhook(requestAuthenticated, w.id, { is_active: !w.is_active })).then(() => hooks.reload())}>
                {w.is_active ? 'Disable' : 'Enable'}
              </button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void rotate(w)}>Rotate secret</button>
              <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                onClick={() => { if (window.confirm('Delete this endpoint and its delivery history?')) void act(() => deleteWebhook(requestAuthenticated, w.id)).then(() => hooks.reload()); }}>Delete</button>
            </div>
            {open === w.id ? <Deliveries webhook={w} /> : null}
          </div>
        ))}
      </Card>
    </div>
  );
}
