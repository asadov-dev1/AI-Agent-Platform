'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, ErrorNote, Loading } from '@/components/ui/panel';
import {
  archiveRelation, createRelation, deleteEntity, deleteRelation, getEntity, getRelation, listEntities, updateEntity,
} from '@/lib/api/memory';
import { useAction, useLoader } from '@/lib/use-loader';
import type { Entity, EntityDetail, EntityType, Relation } from '@/types/memory';
import { CertaintyBadge, SourceList } from '@/components/platform/memory-ui';

export const ENTITY_TYPES: EntityType[] = [
  'person', 'organization', 'project', 'concept', 'document', 'decision', 'repository', 'technology', 'event', 'other',
];

function RelationRow({ relation, entity, names, onChanged }: {
  relation: Relation; entity: Entity; names: Map<number, string>; onChanged: () => void;
}): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const detail = useLoader((r) => (open ? getRelation(r, relation.id) : Promise.resolve(null)), [open, relation.id]);
  const { busy, act } = useAction(setError);
  const outgoing = relation.source_entity_id === entity.id;
  const other = names.get(outgoing ? relation.target_entity_id : relation.source_entity_id) ?? `#${outgoing ? relation.target_entity_id : relation.source_entity_id}`;
  return (
    <li className="report-item">
      <div className="panel-row">
        <span>{outgoing ? `${entity.name} → ${relation.relation_type} → ${other}` : `${other} → ${relation.relation_type} → ${entity.name}`}</span>
        <CertaintyBadge certainty={relation.certainty} />
        <button type="button" className="button-quiet panel-button-sm" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Hide sources' : 'Sources'}</button>
        <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void (async () => { if (await act(() => archiveRelation(requestAuthenticated, relation.id, 'archived'))) onChanged(); })()}>Archive</button>
        <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => {
          if (window.confirm('Delete this relationship?')) void (async () => { if (await act(() => deleteRelation(requestAuthenticated, relation.id))) onChanged(); })();
        }}>Delete</button>
      </div>
      <ErrorNote message={error} />
      {open ? (detail.data ? <SourceList sources={detail.data.sources} /> : <Loading />) : null}
    </li>
  );
}

interface EntityInspectorProps {
  entityId: number; onChanged: () => void; onClose: () => void; onCenter: (id: number) => void; onFindPath: (id: number) => void;
}

/** Source and relationship inspection and editing for one entity. */
export function EntityInspector(props: EntityInspectorProps): ReactElement {
  const detail = useLoader((r) => getEntity(r, props.entityId), [props.entityId]);
  if (detail.loading && !detail.data) return <Card title="Entity"><Loading /></Card>;
  if (!detail.data) return <Card title="Entity"><ErrorNote message={detail.error ?? 'Entity not found.'} /></Card>;
  const e = detail.data.entity;
  return <EntityEditor key={`${e.id}-${e.updated_at}`} {...props} loaded={detail.data} loadError={detail.error} reload={detail.reload} />;
}

function EntityEditor({ loaded, loadError, reload, onChanged, onClose, onCenter, onFindPath }: EntityInspectorProps & {
  loaded: EntityDetail; loadError: string | null; reload: () => Promise<void>;
}): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const entity = loaded.entity;
  const [name, setName] = useState(entity.name);
  const [description, setDescription] = useState(entity.description);
  const [type, setType] = useState<EntityType>(entity.type);
  const [targetQuery, setTargetQuery] = useState('');
  const [targets, setTargets] = useState<Entity[]>([]);
  const [targetId, setTargetId] = useState<number | ''>('');
  const [relationType, setRelationType] = useState('related_to');
  const detail = { data: loaded, error: loadError, reload };

  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    if (await act(fn)) { await reload(); onChanged(); }
  };
  const searchTargets = async (event: FormEvent) => {
    event.preventDefault();
    if (!targetQuery.trim()) return;
    await act(async () => setTargets((await listEntities(requestAuthenticated, targetQuery.trim())).filter((e) => e.id !== entity.id)));
  };

  const names = new Map<number, string>(loaded.neighbours.map((n) => [n.id, n.name]));

  return (
    <Card title={entity.name} actions={<button type="button" className="button-quiet panel-button-sm" onClick={onClose}>Close</button>}>
      <ErrorNote message={error ?? detail.error} />
      <div className="panel-row"><Badge value={entity.type} /><CertaintyBadge certainty={entity.certainty} /><Badge value={entity.status} />
        <span className="panel-muted">confidence {(entity.confidence * 100).toFixed(0)}%{entity.project_id ? ` · project #${entity.project_id}` : ' · all projects'}</span></div>
      <div className="panel-row">
        <button type="button" className="button-secondary panel-button-sm" onClick={() => onCenter(entity.id)}>Show neighbourhood</button>
        <button type="button" className="button-secondary panel-button-sm" onClick={() => onFindPath(entity.id)}>Find path from here…</button>
      </div>

      <label className="field-label" htmlFor="entity-name">Name</label>
      <input id="entity-name" className="field-control" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
      <label className="field-label" htmlFor="entity-description">Description</label>
      <textarea id="entity-description" className="field-control panel-textarea" style={{ minHeight: '4rem' }} value={description} maxLength={1000} onChange={(e) => setDescription(e.target.value)} />
      <div className="panel-row">
        <label className="visually-hidden" htmlFor="entity-type">Type</label>
        <select id="entity-type" className="field-control" style={{ width: 'auto' }} value={type} onChange={(e) => setType(e.target.value as EntityType)}>
          {ENTITY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        <button type="button" className="button-primary panel-button-sm" disabled={busy || name.trim().length < 2 || (name === entity.name && description === entity.description && type === entity.type)}
          onClick={() => void run(() => updateEntity(requestAuthenticated, entity.id, { name: name.trim(), description, type }))}>Save</button>
        {entity.certainty !== 'stated' ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void run(() => updateEntity(requestAuthenticated, entity.id, { certainty: 'stated' }))}>Confirm as accurate</button> : null}
        <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void run(() => updateEntity(requestAuthenticated, entity.id, { status: entity.status === 'active' ? 'archived' : 'active' }))}>{entity.status === 'active' ? 'Archive' : 'Restore'}</button>
        <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => {
          if (!window.confirm(`Delete “${entity.name}” and its relationships?`)) return;
          void (async () => { setError(null); if (await act(() => deleteEntity(requestAuthenticated, entity.id))) { onChanged(); onClose(); } })();
        }}>Delete</button>
      </div>

      <h3 className="panel-card-title">Relationships</h3>
      {loaded.relations.length === 0 ? <p className="panel-muted">No relationships yet.</p> : (
        <ul className="panel-stack" aria-label="Relationships">
          {loaded.relations.map((rel) => <RelationRow key={rel.id} relation={rel} entity={entity} names={names} onChanged={() => void run(async () => undefined)} />)}
        </ul>
      )}
      <form className="panel-stack" onSubmit={(e) => void searchTargets(e)} aria-label="Add relationship">
        <label className="field-label" htmlFor="relation-target-q">Connect to another entity</label>
        <div className="panel-row">
          <input id="relation-target-q" className="field-control" style={{ flex: 1 }} value={targetQuery} onChange={(e) => setTargetQuery(e.target.value)} placeholder="Find an entity by name" />
          <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Find</button>
        </div>
        {targets.length ? (
          <div className="panel-row">
            <label className="visually-hidden" htmlFor="relation-target">Target</label>
            <select id="relation-target" className="field-control" style={{ width: 'auto' }} value={targetId} onChange={(e) => setTargetId(e.target.value ? Number(e.target.value) : '')}>
              <option value="">Choose…</option>{targets.map((t) => <option key={t.id} value={t.id}>{t.name} ({t.type})</option>)}
            </select>
            <label className="visually-hidden" htmlFor="relation-type">Relationship</label>
            <input id="relation-type" className="field-control" style={{ width: '10rem' }} value={relationType} maxLength={48} onChange={(e) => setRelationType(e.target.value)} />
            <button type="button" className="button-primary panel-button-sm" disabled={busy || targetId === '' || relationType.trim().length < 2}
              onClick={() => void run(async () => { await createRelation(requestAuthenticated, entity.id, Number(targetId), relationType.trim()); setTargets([]); setTargetId(''); setTargetQuery(''); })}>Connect</button>
          </div>
        ) : null}
      </form>

      <h3 className="panel-card-title">Sources</h3>
      <SourceList sources={loaded.sources} />
      <h3 className="panel-card-title">Linked memories</h3>
      {loaded.memories.length === 0 ? <p className="panel-muted">No memory mentions this entity.</p> : (
        <ul className="panel-stack" aria-label="Linked memories">{loaded.memories.map((m) => <li key={m.id} className="report-item">{m.content}</li>)}</ul>
      )}
    </Card>
  );
}
