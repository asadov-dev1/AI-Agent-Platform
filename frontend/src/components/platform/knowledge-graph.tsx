'use client';

import { useMemo, useState, type FormEvent, type KeyboardEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import { createEntity, findPath, getGraph, listEntities } from '@/lib/api/memory';
import { layoutGraph } from '@/lib/graph-layout';
import { useAction, useLoader } from '@/lib/use-loader';
import type { Entity, EntityType, GraphPath } from '@/types/memory';
import { ENTITY_TYPES, EntityInspector } from '@/components/platform/entity-inspector';

const W = 820;
const H = 520;
const NODE_COLOR: Record<string, string> = {
  person: '#f59e0b', organization: '#a78bfa', project: '#38bdf8', concept: '#94a3b8', document: '#34d399',
  decision: '#f472b6', repository: '#fb7185', technology: '#22d3ee', event: '#facc15', other: '#cbd5e1',
};

/** ``initialEntityId`` focuses the graph on an entity when the tab opens (e.g. from a memory). */
export function KnowledgeGraph({ initialEntityId }: { initialEntityId: number | null }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [center, setCenter] = useState<number | null>(initialEntityId);
  const [depth, setDepth] = useState(1);
  const [selected, setSelected] = useState<number | null>(initialEntityId);
  const [typeFilter, setTypeFilter] = useState<EntityType | ''>('');
  const [search, setSearch] = useState('');
  const [found, setFound] = useState<Entity[] | null>(null);
  const [pathFrom, setPathFrom] = useState<number | null>(null);
  const [path, setPath] = useState<GraphPath | null>(null);
  const [newName, setNewName] = useState('');
  const [newType, setNewType] = useState<EntityType>('concept');
  const graph = useLoader((r) => getGraph(r, center, depth), [center, depth]);
  const { busy, act } = useAction(setError);

  const nodes = useMemo(() => (graph.data?.nodes ?? []).filter((n) => !typeFilter || n.type === typeFilter), [graph.data, typeFilter]);
  const visible = useMemo(() => new Set(nodes.map((n) => n.id)), [nodes]);
  const edges = useMemo(() => (graph.data?.edges ?? []).filter((e) => visible.has(e.source_entity_id) && visible.has(e.target_entity_id)), [graph.data, visible]);
  const positions = useMemo(
    () => layoutGraph(nodes.map((n) => ({ id: n.id })), edges.map((e) => ({ source: e.source_entity_id, target: e.target_entity_id })), W, H),
    [nodes, edges],
  );
  const pathNodes = new Set(path?.found ? path.nodes.map((n) => n.id) : []);
  const pathEdges = new Set(path?.found ? path.edges.map((e) => e.id) : []);

  const pick = async (id: number) => {
    if (pathFrom !== null && pathFrom !== id) {
      const from = pathFrom;
      setPathFrom(null);
      setError(null);
      await act(async () => setPath(await findPath(requestAuthenticated, from, id)));
      return;
    }
    setSelected(id);
  };
  const onKey = (event: KeyboardEvent, id: number) => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); void pick(id); }
  };
  const doSearch = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    await act(async () => setFound(search.trim() ? await listEntities(requestAuthenticated, search.trim()) : null));
  };
  const add = async (event: FormEvent) => {
    event.preventDefault();
    if (newName.trim().length < 2) return;
    setError(null);
    if (await act(async () => { const e = await createEntity(requestAuthenticated, newName.trim(), newType, ''); setSelected(e.id); })) {
      setNewName(''); await graph.reload();
    }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? graph.error} />
      <Card title="Explore">
        <div className="panel-row">
          <form className="panel-row" style={{ flex: 1 }} onSubmit={(e) => void doSearch(e)} role="search" aria-label="Find entities">
            <label className="visually-hidden" htmlFor="kg-search">Find an entity</label>
            <input id="kg-search" className="field-control" style={{ flex: 1, minWidth: '10rem' }} value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find an entity by name or description" />
            <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Find</button>
          </form>
          <label className="visually-hidden" htmlFor="kg-type">Entity type</label>
          <select id="kg-type" className="field-control" style={{ width: 'auto' }} value={typeFilter} onChange={(e) => setTypeFilter(e.target.value as EntityType | '')}>
            <option value="">All types</option>{ENTITY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
          <label className="visually-hidden" htmlFor="kg-depth">Depth</label>
          <select id="kg-depth" className="field-control" style={{ width: 'auto' }} value={depth} disabled={center === null} onChange={(e) => setDepth(Number(e.target.value))}>
            <option value={1}>1 hop</option><option value={2}>2 hops</option><option value={3}>3 hops</option>
          </select>
          {center !== null ? <button type="button" className="button-secondary panel-button-sm" onClick={() => { setCenter(null); setPath(null); }}>Show everything</button> : null}
        </div>
        {found ? (found.length === 0 ? <Empty>No entity matches.</Empty> : (
          <div className="panel-row" aria-label="Search results">
            {found.map((e) => <button key={e.id} type="button" className="button-secondary panel-button-sm" onClick={() => { setSelected(e.id); setCenter(e.id); setFound(null); }}>{e.name} <span className="panel-muted">({e.type})</span></button>)}
          </div>
        )) : null}
        <form className="panel-row" onSubmit={(e) => void add(e)} aria-label="Add entity">
          <label className="visually-hidden" htmlFor="kg-new-name">New entity name</label>
          <input id="kg-new-name" className="field-control" style={{ flex: 1, minWidth: '10rem' }} value={newName} maxLength={200} onChange={(e) => setNewName(e.target.value)} placeholder="Add an entity (person, project, decision…)" />
          <label className="visually-hidden" htmlFor="kg-new-type">New entity type</label>
          <select id="kg-new-type" className="field-control" style={{ width: 'auto' }} value={newType} onChange={(e) => setNewType(e.target.value as EntityType)}>{ENTITY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}</select>
          <button type="submit" className="button-secondary panel-button-sm" disabled={busy || newName.trim().length < 2}>Add</button>
        </form>
        {pathFrom !== null ? <p role="status" className="panel-muted">Choose the entity to connect to… <button type="button" className="button-quiet panel-button-sm" onClick={() => setPathFrom(null)}>Cancel</button></p> : null}
        {path ? (
          <p role="status">
            {path.found
              ? `Path: ${path.nodes.map((n) => n.name).join(' → ')}`
              : 'No relationship path within 3 hops.'}{' '}
            <button type="button" className="button-quiet panel-button-sm" onClick={() => setPath(null)}>Clear</button>
          </p>
        ) : null}
      </Card>

      <div className="panel-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(22rem, 1fr))' }}>
        <Card title={`Graph${graph.data ? ` (${nodes.length} entities, ${edges.length} relationships${graph.data.truncated ? ', truncated' : ''})` : ''}`}>
          {graph.loading && !graph.data ? <Loading /> : null}
          {graph.data && nodes.length === 0 ? <Empty>{center === null ? 'The knowledge graph is empty. Entities appear as agents finish work, or add one above.' : 'Nothing is connected here.'}</Empty> : null}
          {nodes.length ? (
            <svg role="group" aria-label="Knowledge graph" viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', height: 'auto', maxHeight: '34rem' }}>
              {edges.map((e) => {
                const a = positions.get(e.source_entity_id); const b = positions.get(e.target_entity_id);
                if (!a || !b) return null;
                const on = pathEdges.has(e.id);
                return (
                  <g key={e.id}>
                    <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={on ? '#facc15' : '#64748b'} strokeWidth={on ? 3 : 1.2} strokeDasharray={e.certainty === 'stated' ? undefined : '5 4'} />
                    <text x={(a.x + b.x) / 2} y={(a.y + b.y) / 2} fontSize="10" fill="#94a3b8" textAnchor="middle">{e.relation_type}</text>
                  </g>
                );
              })}
              {nodes.map((n) => {
                const p = positions.get(n.id); if (!p) return null;
                const isSel = selected === n.id;
                return (
                  <g key={n.id} role="button" tabIndex={0} aria-label={`${n.name}, ${n.type}${n.certainty === 'stated' ? '' : `, ${n.certainty}`}`} aria-pressed={isSel}
                    onClick={() => void pick(n.id)} onKeyDown={(e) => onKey(e, n.id)} style={{ cursor: 'pointer' }}>
                    <circle cx={p.x} cy={p.y} r={isSel ? 15 : 11} fill={NODE_COLOR[n.type] ?? '#94a3b8'} fillOpacity={n.certainty === 'stated' ? 1 : 0.55}
                      stroke={pathNodes.has(n.id) ? '#facc15' : isSel ? '#fff' : 'none'} strokeWidth={3} />
                    <text x={p.x} y={p.y + 26} fontSize="11" fill="#e2e8f0" textAnchor="middle">{n.name.length > 22 ? `${n.name.slice(0, 21)}…` : n.name}</text>
                  </g>
                );
              })}
            </svg>
          ) : null}
          {nodes.length ? <p className="panel-muted">Select an entity to inspect its sources and relationships. Faded nodes and dashed lines are not confirmed.</p> : null}
          {nodes.length ? (
            <details>
              <summary>List view</summary>
              <ul className="panel-stack">{nodes.map((n) => <li key={n.id}><button type="button" className="button-quiet" onClick={() => void pick(n.id)}>{n.name}</button> <span className="panel-muted">{n.type}</span></li>)}</ul>
            </details>
          ) : null}
        </Card>
        {selected !== null ? (
          <EntityInspector entityId={selected} onChanged={() => void graph.reload()} onClose={() => setSelected(null)}
            onCenter={(id) => { setCenter(id); setPath(null); }} onFindPath={(id) => { setPathFrom(id); setPath(null); }} />
        ) : null}
      </div>
    </div>
  );
}
