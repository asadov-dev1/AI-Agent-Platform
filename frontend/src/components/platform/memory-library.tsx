'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import { createMemory, listMemories, searchMemories, type MemoryFilters } from '@/lib/api/memory';
import { listProjects } from '@/lib/api/workspaces';
import { useAction, useLoader } from '@/lib/use-loader';
import type { Certainty, MemoryItem, MemoryKind, MemoryScope, MemorySearchHit, MemoryTier } from '@/types/memory';
import { CertaintyBadge, memoryMeta, SCOPE_LABEL, TIER_LABEL } from '@/components/platform/memory-ui';
import { MemoryInspector } from '@/components/platform/memory-inspector';

type StatusFilter = NonNullable<MemoryFilters['status']>;

export function MemoryLibrary({ onOpenEntity, onChanged }: { onOpenEntity: (id: number) => void; onChanged: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [scope, setScope] = useState<MemoryScope | ''>('');
  const [tier, setTier] = useState<MemoryTier | ''>('');
  const [certainty, setCertainty] = useState<Certainty | ''>('');
  const [status, setStatus] = useState<StatusFilter>('active');
  const [query, setQuery] = useState('');
  const [hits, setHits] = useState<MemorySearchHit[] | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [older, setOlder] = useState<MemoryItem[]>([]);
  const [exhausted, setExhausted] = useState(false);
  const [content, setContent] = useState('');
  const [kind, setKind] = useState<MemoryKind>('note');
  const [newScope, setNewScope] = useState<'user' | 'project'>('user');
  const [newProject, setNewProject] = useState<number | ''>('');
  const filters: MemoryFilters = { scope, tier, certainty, status };
  const page = useLoader((r) => listMemories(r, filters), [scope, tier, certainty, status]);
  const projects = useLoader((r) => listProjects(r, { limit: 100 }));
  const { busy, act } = useAction(setError);

  const refresh = async () => { setOlder([]); setExhausted(false); await page.reload(); onChanged(); };
  const items = [...(page.data ?? []), ...older];

  const add = async (event: FormEvent) => {
    event.preventDefault();
    if (!content.trim() || (newScope === 'project' && newProject === '')) return;
    setError(null);
    if (await act(() => createMemory(requestAuthenticated, {
      content: content.trim(), kind, scope: newScope, project_id: newScope === 'project' ? Number(newProject) : null,
    }))) { setContent(''); await refresh(); }
  };
  const search = async (event: FormEvent) => {
    event.preventDefault();
    if (!query.trim()) { setHits(null); return; }
    setError(null);
    await act(async () => setHits(await searchMemories(requestAuthenticated, query.trim())));
  };
  const loadOlder = async () => {
    const last = items[items.length - 1];
    if (!last) return;
    await act(async () => {
      const more = await listMemories(requestAuthenticated, { ...filters, beforeId: last.id });
      setOlder((current) => [...current, ...more]);
      if (more.length === 0) setExhausted(true);
    });
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? page.error} />
      <Card title="Remember something">
        <form className="panel-stack" onSubmit={(e) => void add(e)}>
          <label className="field-label" htmlFor="memory-content">What should be remembered?</label>
          <textarea id="memory-content" className="field-control panel-textarea" value={content} maxLength={4000} onChange={(e) => setContent(e.target.value)} placeholder="e.g. I prefer metric units and concise answers." />
          <div className="panel-row">
            <label className="visually-hidden" htmlFor="memory-kind">Kind</label>
            <select id="memory-kind" className="field-control" style={{ width: 'auto' }} value={kind} onChange={(e) => setKind(e.target.value as MemoryKind)}>
              <option value="note">Note</option><option value="fact">Fact</option><option value="preference">Preference</option><option value="decision">Decision</option>
            </select>
            <label className="visually-hidden" htmlFor="memory-new-scope">Where to recall it</label>
            <select id="memory-new-scope" className="field-control" style={{ width: 'auto' }} value={newScope} onChange={(e) => setNewScope(e.target.value as 'user' | 'project')}>
              <option value="user">{SCOPE_LABEL.user}</option><option value="project">{SCOPE_LABEL.project}</option>
            </select>
            {newScope === 'project' ? (
              <>
                <label className="visually-hidden" htmlFor="memory-new-project">Project</label>
                <select id="memory-new-project" className="field-control" style={{ width: 'auto' }} value={newProject} onChange={(e) => setNewProject(e.target.value ? Number(e.target.value) : '')}>
                  <option value="">Choose a project…</option>
                  {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
              </>
            ) : null}
            <button type="submit" className="button-primary panel-button-sm" disabled={busy || !content.trim() || (newScope === 'project' && newProject === '')}>Save</button>
          </div>
        </form>
      </Card>

      <Card title="Search">
        <form className="panel-row" onSubmit={(e) => void search(e)}>
          <label className="visually-hidden" htmlFor="memory-query">Search memories</label>
          <input id="memory-query" className="field-control" style={{ flex: 1 }} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search by meaning, keyword or related entity" />
          <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Search</button>
        </form>
        {hits ? (hits.length === 0 ? <Empty>No matching memories.</Empty> : hits.map((h) => (
          <div key={h.memory.id} className="panel-row">
            <button type="button" className="button-quiet panel-button-sm" onClick={() => setSelected(h.memory.id)} aria-label={`Inspect memory: ${h.memory.content.slice(0, 40)}`}>Inspect</button>
            <span style={{ flex: 1 }}>{h.memory.content}</span>
            <CertaintyBadge certainty={h.memory.certainty} />
            <span className="panel-muted" title="Relevance combines match quality, freshness, confidence and certainty">
              {h.matched_by.join(' + ')}{h.graph_hops !== null ? ` (${h.graph_hops} hop${h.graph_hops === 1 ? '' : 's'})` : ''} · relevance {(h.relevance * 100).toFixed(0)}%
            </span>
          </div>
        ))) : null}
      </Card>

      <div className={selected !== null ? 'panel-grid' : undefined} style={selected !== null ? { gridTemplateColumns: 'repeat(auto-fit, minmax(20rem, 1fr))' } : undefined}>
        <Card title={`Library${page.data ? ` (${items.length}${exhausted || (page.data.length < 50 && older.length === 0) ? '' : '+'})` : ''}`}>
          <div className="panel-row" role="group" aria-label="Filters">
            <label className="visually-hidden" htmlFor="filter-scope">Scope</label>
            <select id="filter-scope" className="field-control" style={{ width: 'auto' }} value={scope} onChange={(e) => { setOlder([]); setScope(e.target.value as MemoryScope | ''); }}>
              <option value="">Any scope</option>{(Object.keys(SCOPE_LABEL) as MemoryScope[]).map((s) => <option key={s} value={s}>{SCOPE_LABEL[s]}</option>)}
            </select>
            <label className="visually-hidden" htmlFor="filter-tier">Tier</label>
            <select id="filter-tier" className="field-control" style={{ width: 'auto' }} value={tier} onChange={(e) => { setOlder([]); setTier(e.target.value as MemoryTier | ''); }}>
              <option value="">Any tier</option>{Object.entries(TIER_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <label className="visually-hidden" htmlFor="filter-certainty">Certainty</label>
            <select id="filter-certainty" className="field-control" style={{ width: 'auto' }} value={certainty} onChange={(e) => { setOlder([]); setCertainty(e.target.value as Certainty | ''); }}>
              <option value="">Any certainty</option><option value="stated">Confirmed</option><option value="inferred">Inferred</option><option value="uncertain">Uncertain</option>
            </select>
            <label className="visually-hidden" htmlFor="filter-status">Status</label>
            <select id="filter-status" className="field-control" style={{ width: 'auto' }} value={status} onChange={(e) => { setOlder([]); setStatus(e.target.value as StatusFilter); }}>
              <option value="active">Active</option><option value="archived">Archived</option><option value="superseded">History (superseded)</option><option value="all">All</option>
            </select>
          </div>
          {page.loading && !page.data ? <Loading /> : null}
          {page.data && items.length === 0 ? <Empty>{status === 'active' && !scope && !tier && !certainty ? 'Nothing remembered yet.' : 'No memories match these filters.'}</Empty> : null}
          {items.map((m) => (
            <div key={m.id} className="panel-row">
              <Badge value={m.kind} />
              <button type="button" className="button-quiet" style={{ flex: 1, textAlign: 'left' }} aria-pressed={selected === m.id} onClick={() => setSelected(m.id)} aria-label={`Inspect memory: ${m.content.slice(0, 40)}`}>{m.content}</button>
              <CertaintyBadge certainty={m.certainty} />
              <span className="panel-muted">{memoryMeta(m)} · {formatDate(m.created_at)}</span>
            </div>
          ))}
          {page.data && page.data.length >= 50 && !exhausted ? (
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void loadOlder()}>Load older</button>
          ) : null}
        </Card>
        {selected !== null ? (
          <MemoryInspector memoryId={selected} onChanged={() => void refresh()} onClose={() => setSelected(null)} onOpenEntity={onOpenEntity} />
        ) : null}
      </div>
    </div>
  );
}
