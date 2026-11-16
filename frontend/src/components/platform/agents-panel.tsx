'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import {
  createAgent, deleteAgent, installAgent, listMarketplace, listMyAgents, listPendingReview, listTools,
  publishAgent, reviewAgent, uninstallAgent, unpublishAgent, updateAgent,
} from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import type { CustomAgent } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage } from '@/components/ui/panel';

const BLANK = { name: '', description: '', system_prompt: '', allowed_tool_ids: [] as string[] };

export function AgentsPanel({ canModerate }: { canModerate: boolean }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<CustomAgent | null>(null);
  const [form, setForm] = useState(BLANK);
  const [search, setSearch] = useState('');
  const { busy, act } = useAction(setError);
  const mine = useLoader((req) => listMyAgents(req));
  const tools = useLoader((req) => listTools(req));
  const market = useLoader((req) => listMarketplace(req, search || undefined), [search]);
  const pending = useLoader((req) => (canModerate ? listPendingReview(req) : Promise.resolve([])), [canModerate]);

  const reloadAll = async () => { await Promise.all([mine.reload(), market.reload(), pending.reload()]); };
  const startEdit = (agent: CustomAgent | null) => {
    setEditing(agent);
    setForm(agent ? { name: agent.name, description: agent.description, system_prompt: agent.system_prompt, allowed_tool_ids: agent.allowed_tool_ids } : BLANK);
  };
  const toggleTool = (id: string) =>
    setForm((f) => ({ ...f, allowed_tool_ids: f.allowed_tool_ids.includes(id) ? f.allowed_tool_ids.filter((t) => t !== id) : [...f.allowed_tool_ids, id] }));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    const ok = await act(() => editing
      ? updateAgent(r, editing.id, form)
      : createAgent(r, { ...form, default_model: null }));
    if (ok) { startEdit(null); await reloadAll(); }
  };
  const run = async (fn: () => Promise<unknown>) => { if (await act(fn)) await reloadAll(); };

  return (
    <PanelPage title="Agents" description="Build your own agents, share them through the marketplace after review, and install agents others published.">
      <ErrorNote message={error ?? mine.error ?? market.error} />

      <Card title={editing ? `Edit “${editing.name}”` : 'New agent'}>
        <form className="panel-stack" onSubmit={(e) => void submit(e)}>
          <label className="field-label" htmlFor="agent-name">Name</label>
          <input id="agent-name" className="field-control" value={form.name} minLength={2} maxLength={80} required onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <label className="field-label" htmlFor="agent-description">Description</label>
          <input id="agent-description" className="field-control" value={form.description} maxLength={500} onChange={(e) => setForm({ ...form, description: e.target.value })} />
          <label className="field-label" htmlFor="agent-prompt">Instructions (system prompt)</label>
          <textarea id="agent-prompt" className="field-control panel-textarea" value={form.system_prompt} minLength={10} maxLength={8000} required onChange={(e) => setForm({ ...form, system_prompt: e.target.value })} />
          <fieldset className="panel-stack">
            <legend className="field-label">Tools this agent may use</legend>
            {tools.data?.map((t) => (
              <label key={t.tool_id} className="panel-row">
                <input type="checkbox" checked={form.allowed_tool_ids.includes(t.tool_id)} onChange={() => toggleTool(t.tool_id)} />
                <span>{t.tool_id}</span>
                <Badge value={t.risk_level} />
                {t.requires_approval ? <span className="panel-muted">asks you before each use</span> : null}
              </label>
            ))}
          </fieldset>
          <div className="panel-row">
            <button type="submit" className="button-primary panel-button-sm" disabled={busy}>{editing ? 'Save changes' : 'Create agent'}</button>
            {editing ? <button type="button" className="button-quiet panel-button-sm" onClick={() => startEdit(null)}>Cancel</button> : null}
          </div>
          {editing?.visibility === 'public' ? <span className="panel-muted">Changing instructions or tools of a published agent sends it back to review.</span> : null}
        </form>
      </Card>

      <Card title="My agents">
        {mine.loading && !mine.data ? <Loading /> : null}
        {mine.data && mine.data.length === 0 ? <Empty>You have not created any agents.</Empty> : null}
        {mine.data?.map((a) => (
          <div key={a.id} className="panel-stack">
            <div className="panel-row">
              <strong>{a.name}</strong><Badge value={a.visibility} />
              {a.visibility === 'public' ? <Badge value={a.review_status} /> : null}
              <span className="panel-muted">{a.install_count} installs · tools: {a.allowed_tool_ids.join(', ') || 'none'}</span>
            </div>
            {a.review_note ? <span className="panel-muted">Reviewer note: {a.review_note}</span> : null}
            <div className="panel-row">
              <button type="button" className="button-quiet panel-button-sm" onClick={() => startEdit(a)}>Edit</button>
              {a.visibility === 'private'
                ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void run(() => publishAgent(r, a.id))}>Submit to marketplace</button>
                : <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(() => unpublishAgent(r, a.id))}>Unpublish</button>}
              <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => { if (window.confirm(`Delete ${a.name}?`)) void run(() => deleteAgent(r, a.id)); }}>Delete</button>
            </div>
          </div>
        ))}
      </Card>

      <Card title="Marketplace" actions={<input aria-label="Search the marketplace" className="field-control" style={{ width: '14rem' }} placeholder="Search" value={search} onChange={(e) => setSearch(e.target.value)} />}>
        {market.loading && !market.data ? <Loading /> : null}
        {market.data && market.data.length === 0 ? <Empty>No published agents match.</Empty> : null}
        <div className="panel-grid">
          {market.data?.map((a) => (
            <div key={a.id} className="panel-card">
              <strong>{a.name}</strong>
              <span className="panel-muted">{a.description || 'No description.'}</span>
              <span className="panel-muted">Tools: {a.allowed_tool_ids.join(', ') || 'none'} · {a.install_count} installs</span>
              {a.is_own ? <Badge value="yours" /> : a.installed
                ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(() => uninstallAgent(r, a.id))}>Uninstall</button>
                : <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void run(() => installAgent(r, a.id))}>Install</button>}
            </div>
          ))}
        </div>
      </Card>

      {canModerate ? (
        <Card title="Moderation queue">
          {pending.data && pending.data.length === 0 ? <Empty>No agents are waiting for review.</Empty> : null}
          {pending.data?.map((a) => (
            <div key={a.id} className="panel-stack">
              <strong>{a.name}</strong>
              <span className="panel-muted">Tools: {a.allowed_tool_ids.join(', ') || 'none'}</span>
              <pre className="panel-pre">{a.system_prompt}</pre>
              <div className="panel-row">
                <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void run(() => reviewAgent(r, a.id, true))}>Approve</button>
                <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => { const note = window.prompt('Reason for rejection (shown to the author):') ?? undefined; void run(() => reviewAgent(r, a.id, false, note)); }}>Reject</button>
              </div>
            </div>
          ))}
        </Card>
      ) : null}
    </PanelPage>
  );
}
