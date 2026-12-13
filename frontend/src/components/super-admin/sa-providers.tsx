'use client';

import { useState, type ReactElement } from 'react';

import { ProviderManagement } from '@/components/platform/provider-management';
import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import {
  saProviderCreate, saProviderDelete, saProviderTest, saProviderUpdate, saProviders, type SaProvider, type SaProviderTest,
} from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

const EMPTY = { slug: '', display_name: '', endpoint: '', api_key: '', models: '' };
const splitModels = (text: string) => text.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);

/** Add any OpenAI-compatible AI provider without touching env or code. The
 * key is encrypted on the server and never shown again (only its last 4
 * characters). Models become usable as p/<id>/<model> within ~10 s. */
export function SaProviders({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const list = useLoader((req) => saProviders(req));
  const [form, setForm] = useState(EMPTY);
  const [editing, setEditing] = useState<SaProvider | null>(null);
  const [tests, setTests] = useState<Record<number, SaProviderTest>>({});
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setError(null); setNote(null);
    try { await fn(); setNote(ok); await list.reload(); } catch (e) { setError(e instanceof Error ? e.message : 'Request failed'); }
  };
  const startEdit = (p: SaProvider | null) => {
    setEditing(p);
    setForm(p ? { slug: p.slug, display_name: p.display_name, endpoint: p.endpoint, api_key: '', models: p.models.join('\n') } : EMPTY);
  };
  const submit = () => run(async () => {
    if (editing) {
      await saProviderUpdate(r, editing.id, {
        display_name: form.display_name, endpoint: form.endpoint, models: splitModels(form.models),
        ...(form.api_key ? { api_key: form.api_key } : {}),
      });
    } else {
      await saProviderCreate(r, { ...form, models: splitModels(form.models) });
    }
    startEdit(null);
  }, editing ? 'Provider updated.' : 'Provider added. Its models are usable within about 10 seconds.');
  const test = (p: SaProvider, discover: boolean) => run(async () => {
    const result = await saProviderTest(r, p.id, discover);
    setTests((t) => ({ ...t, [p.id]: result }));
    if (discover && result.models.length) setForm((f) => ({ ...f, models: [...new Set([...splitModels(f.models), ...result.models])].join('\n') }));
  }, 'Connection checked.');

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {note ? <div className="badge badge-ok" role="status">{note}</div> : null}
      <Card title="Connected providers" actions={<button type="button" className="button-secondary" onClick={() => startEdit(null)}>Add provider</button>}>
        <p className="panel-muted">Any API that speaks the OpenAI chat-completions format (for example OpenAI, Mistral, DeepSeek, Together, Fireworks or your own gateway). No environment variable or code change is needed. Restrict models afterwards in Models & routing.</p>
        {!list.data ? <Loading /> : list.data.length === 0 ? <Empty>No providers added here yet. OpenRouter and Groq from server configuration still work.</Empty> : (
          <div className="table-scroll"><table className="data-table">
            <thead><tr><th>Provider</th><th>Endpoint</th><th>Key</th><th>Models</th><th>Status</th><th /></tr></thead>
            <tbody>{list.data.map((p) => {
              const t = tests[p.id];
              return (
                <tr key={p.id}>
                  <td><strong>{p.display_name}</strong><br /><code>{p.slug}</code></td>
                  <td><code>{p.endpoint}</code></td>
                  <td><code>{p.api_key_hint}</code></td>
                  <td>{p.models.length}</td>
                  <td><Badge value={p.enabled ? 'enabled' : 'disabled'} />{t ? <div className="panel-muted">{t.ok ? `OK · ${t.latency_ms} ms` : `Failed: ${t.error}`}</div> : null}</td>
                  <td className="panel-row">
                    <button type="button" className="button-quiet" onClick={() => void test(p, false)}>Test</button>
                    <button type="button" className="button-quiet" onClick={() => startEdit(p)}>Edit</button>
                    <button type="button" className="button-quiet" onClick={() => void run(() => saProviderUpdate(r, p.id, { enabled: !p.enabled }), p.enabled ? 'Disabled.' : 'Enabled.')}>{p.enabled ? 'Disable' : 'Enable'}</button>
                    <button type="button" className="button-quiet" onClick={() => confirm({ title: `Delete ${p.display_name}?`, body: 'Its models stop working immediately and the stored key is destroyed.', confirmLabel: 'Delete', danger: true, typeToConfirm: p.slug, onConfirm: () => run(() => saProviderDelete(r, p.id), 'Deleted.') })}>Delete</button>
                  </td>
                </tr>
              );
            })}</tbody>
          </table></div>
        )}
      </Card>
      <Card title={editing ? `Edit ${editing.display_name}` : 'Add provider'}>
        <div className="panel-row">
          <label className="field-label">Id (lowercase, used in model ids)<input className="field-control" disabled={!!editing} maxLength={40} value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} placeholder="openai" /></label>
          <label className="field-label">Display name<input className="field-control" maxLength={80} value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} placeholder="OpenAI" /></label>
        </div>
        <label className="field-label">Endpoint (https; base URL or full /chat/completions URL)<input className="field-control" maxLength={280} value={form.endpoint} onChange={(e) => setForm({ ...form, endpoint: e.target.value })} placeholder="https://api.openai.com/v1" /></label>
        <label className="field-label">API key {editing ? `(leave empty to keep …${editing.api_key_hint.slice(1)})` : ''}<input className="field-control" type="password" autoComplete="off" maxLength={500} value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} /></label>
        <label className="field-label">Models (one per line, the provider’s own ids)<textarea className="field-control" rows={6} value={form.models} onChange={(e) => setForm({ ...form, models: e.target.value })} placeholder={'gpt-4o\ngpt-4o-mini'} /></label>
        {form.slug && splitModels(form.models).length ? <p className="panel-muted">Usable as: {splitModels(form.models).slice(0, 3).map((m) => <code key={m}>p/{form.slug}/{m} </code>)}{splitModels(form.models).length > 3 ? '…' : ''}</p> : null}
        <div className="panel-row">
          <button type="button" className="button-primary" disabled={!form.slug || !form.display_name || !form.endpoint || (!editing && !form.api_key)} onClick={() => void submit()}>{editing ? 'Save' : 'Add provider'}</button>
          {editing ? <button type="button" className="button-secondary" onClick={() => void test(editing, true)}>Fetch model list from provider</button> : null}
          {editing ? <button type="button" className="button-quiet" onClick={() => startEdit(null)}>Cancel</button> : null}
        </div>
      </Card>
      <ProviderManagement />
    </div>
  );
}
