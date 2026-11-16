'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { createMemory, deleteAllMemories, deleteMemory, listMemories, searchMemories } from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import type { MemorySearchHit } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';

export function MemoryPanel(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [content, setContent] = useState('');
  const [kind, setKind] = useState('note');
  const [query, setQuery] = useState('');
  const [hits, setHits] = useState<MemorySearchHit[] | null>(null);
  const memories = useLoader((r) => listMemories(r));
  const { busy, act } = useAction(setError);

  const add = async (event: FormEvent) => {
    event.preventDefault();
    if (!content.trim()) return;
    setError(null);
    if (await act(() => createMemory(requestAuthenticated, content.trim(), kind, null))) {
      setContent('');
      await memories.reload();
    }
  };
  const search = async (event: FormEvent) => {
    event.preventDefault();
    if (!query.trim()) { setHits(null); return; }
    setError(null);
    await act(async () => setHits(await searchMemories(requestAuthenticated, query.trim())));
  };
  const remove = async (id: number) => {
    if (await act(() => deleteMemory(requestAuthenticated, id))) {
      setHits((current) => current?.filter((h) => h.memory.id !== id) ?? null);
      await memories.reload();
    }
  };
  const forgetAll = async () => {
    if (!window.confirm('Delete everything the platform remembers about you? This cannot be undone.')) return;
    if (await act(() => deleteAllMemories(requestAuthenticated))) { setHits(null); await memories.reload(); }
  };

  return (
    <PanelPage
      title="Memory"
      description="Facts and preferences the platform remembers across conversations. Agents recall what is relevant; you decide what is kept."
      actions={<button type="button" className="button-secondary panel-button-sm" onClick={() => void forgetAll()} disabled={busy || !memories.data?.length}>Forget everything</button>}
    >
      <ErrorNote message={error ?? memories.error} />
      <Card title="Remember something">
        <form className="panel-stack" onSubmit={(e) => void add(e)}>
          <label className="field-label" htmlFor="memory-content">What should be remembered?</label>
          <textarea id="memory-content" className="field-control panel-textarea" value={content} maxLength={4000} onChange={(e) => setContent(e.target.value)} placeholder="e.g. I prefer metric units and concise answers." />
          <div className="panel-row">
            <label className="visually-hidden" htmlFor="memory-kind">Kind</label>
            <select id="memory-kind" className="field-control" style={{ width: 'auto' }} value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="note">Note</option><option value="fact">Fact</option><option value="preference">Preference</option>
            </select>
            <button type="submit" className="button-primary panel-button-sm" disabled={busy || !content.trim()}>Save</button>
          </div>
        </form>
      </Card>

      <Card title="Search">
        <form className="panel-row" onSubmit={(e) => void search(e)}>
          <label className="visually-hidden" htmlFor="memory-query">Search memories</label>
          <input id="memory-query" className="field-control" style={{ flex: 1 }} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search by meaning or keyword" />
          <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Search</button>
        </form>
        {hits ? (hits.length === 0 ? <Empty>No matching memories.</Empty> : hits.map((h) => (
          <div key={h.memory.id} className="panel-row"><Badge value={h.match} /><span>{h.memory.content}</span><span className="panel-muted">score {h.score.toFixed(3)}</span></div>
        ))) : null}
      </Card>

      <Card title={`All memories${memories.data ? ` (${memories.data.length})` : ''}`}>
        {memories.loading && !memories.data ? <Loading /> : null}
        {memories.data && memories.data.length === 0 ? <Empty>Nothing remembered yet.</Empty> : null}
        {memories.data?.map((m) => (
          <div key={m.id} className="panel-row">
            <Badge value={m.kind} />
            <span style={{ flex: 1 }}>{m.content}</span>
            <span className="panel-muted">{m.source === 'agent' ? 'saved by an agent · ' : ''}{formatDate(m.created_at)}{m.has_embedding ? '' : ' · text search only'}</span>
            <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void remove(m.id)} aria-label={`Delete memory: ${m.content.slice(0, 40)}`}>Delete</button>
          </div>
        ))}
      </Card>
    </PanelPage>
  );
}
