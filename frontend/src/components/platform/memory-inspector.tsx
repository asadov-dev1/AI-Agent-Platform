'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  archiveMemory, changeMemoryScope, confirmMemory, deleteMemory, getMemory, resolveConflict,
  restoreMemory, restoreMemoryVersion, updateMemory,
} from '@/lib/api/memory';
import { listProjects } from '@/lib/api/workspaces';
import { useAction, useLoader } from '@/lib/use-loader';
import type { MemoryDetail, MemoryKind, MemoryScope } from '@/types/memory';
import { CertaintyBadge, memoryMeta, SCOPE_LABEL, SourceList } from '@/components/platform/memory-ui';

const KINDS: MemoryKind[] = ['note', 'fact', 'preference', 'decision', 'summary', 'episode'];

interface InspectorProps {
  memoryId: number;
  onChanged: () => void;
  onClose: () => void;
  onOpenEntity: (entityId: number) => void;
}

/** Source, version, relationship and privacy controls for one memory. */
export function MemoryInspector(props: InspectorProps): ReactElement {
  const detail = useLoader((r) => getMemory(r, props.memoryId), [props.memoryId]);
  if (detail.loading && !detail.data) return <Card title="Memory"><Loading /></Card>;
  if (!detail.data) return <Card title="Memory"><ErrorNote message={detail.error ?? 'Memory not found.'} /></Card>;
  // Re-keyed on every saved change so the editable fields restart from the saved values.
  return <MemoryEditor key={`${detail.data.memory.id}-${detail.data.memory.version}-${detail.data.memory.updated_at}-${detail.data.memory.scope}`}
    {...props} detail={detail.data} loadError={detail.error} reload={detail.reload} />;
}

function MemoryEditor({ detail: loaded, loadError, reload, onChanged, onClose, onOpenEntity }: InspectorProps & {
  detail: MemoryDetail; loadError: string | null; reload: () => Promise<void>;
}): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const projects = useLoader((r) => listProjects(r, { limit: 100 }));
  const { busy, act } = useAction(setError);
  const memory = loaded.memory;
  const [content, setContent] = useState(memory.content);
  const [kind, setKind] = useState<MemoryKind>(memory.kind);
  const [scope, setScope] = useState<MemoryScope>(memory.scope);
  const [projectId, setProjectId] = useState<number | ''>(memory.project_id ?? '');
  const detail = { data: loaded, error: loadError, reload };

  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    if (await act(fn)) { await detail.reload(); onChanged(); }
  };

  const history = memory.status === 'superseded';
  const unconfirmed = memory.certainty !== 'stated';

  return (
    <Card title={`Memory #${memory.id}`} actions={<button type="button" className="button-quiet panel-button-sm" onClick={onClose}>Close</button>}>
      <ErrorNote message={error ?? detail.error} />
      <div className="panel-row">
        <Badge value={memory.status} /><CertaintyBadge certainty={memory.certainty} />
        <span className="panel-muted">confidence {(memory.confidence * 100).toFixed(0)}% · version {memory.version}</span>
      </div>
      <p className="panel-muted">{memoryMeta(memory)} · created {formatDate(memory.created_at)}</p>
      {memory.superseded_by_id ? <p className="panel-muted">Replaced by memory #{memory.superseded_by_id}. Kept as history; it is no longer recalled.</p> : null}

      <label className="field-label" htmlFor="inspector-content">Content</label>
      <textarea id="inspector-content" className="field-control panel-textarea" value={content} maxLength={4000} disabled={history || busy} onChange={(e) => setContent(e.target.value)} />
      <div className="panel-row">
        <label className="visually-hidden" htmlFor="inspector-kind">Kind</label>
        <select id="inspector-kind" className="field-control" style={{ width: 'auto' }} value={kind} disabled={history || busy} onChange={(e) => setKind(e.target.value as MemoryKind)}>
          {KINDS.map((k) => <option key={k} value={k} disabled={k === 'fact' && unconfirmed}>{k}{k === 'fact' && unconfirmed ? ' (confirm first)' : ''}</option>)}
        </select>
        <button type="button" className="button-primary panel-button-sm" disabled={history || busy || !content.trim() || (content === memory.content && kind === memory.kind)}
          onClick={() => void run(() => updateMemory(requestAuthenticated, memory.id, { content: content.trim(), kind }))}>Save changes</button>
        {unconfirmed && !history ? (
          <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void run(() => confirmMemory(requestAuthenticated, memory.id))}>Confirm as true</button>
        ) : null}
        {!history ? (memory.status === 'archived'
          ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void run(() => restoreMemory(requestAuthenticated, memory.id))}>Restore</button>
          : <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void run(() => archiveMemory(requestAuthenticated, memory.id))}>Archive</button>) : null}
        <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => {
          if (!window.confirm('Delete this memory and its history? This cannot be undone.')) return;
          void (async () => { setError(null); if (await act(() => deleteMemory(requestAuthenticated, memory.id))) { onChanged(); onClose(); } })();
        }}>Delete</button>
      </div>

      {!history ? (
        <fieldset className="panel-row" disabled={busy}>
          <legend className="field-label">Where is this recalled?</legend>
          <label className="visually-hidden" htmlFor="inspector-scope">Scope</label>
          <select id="inspector-scope" className="field-control" style={{ width: 'auto' }} value={scope} onChange={(e) => setScope(e.target.value as MemoryScope)}>
            <option value="user">{SCOPE_LABEL.user}</option><option value="project">{SCOPE_LABEL.project}</option>
            {memory.scope === 'workspace' ? <option value="workspace">{SCOPE_LABEL.workspace}</option> : null}
            {memory.scope === 'agent' ? <option value="agent">{SCOPE_LABEL.agent}</option> : null}
          </select>
          {scope === 'project' ? (
            <>
              <label className="visually-hidden" htmlFor="inspector-project">Project</label>
              <select id="inspector-project" className="field-control" style={{ width: 'auto' }} value={projectId} onChange={(e) => setProjectId(e.target.value ? Number(e.target.value) : '')}>
                <option value="">Choose a project…</option>
                {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </>
          ) : null}
          <button type="button" className="button-secondary panel-button-sm"
            disabled={scope === memory.scope && (scope !== 'project' || projectId === memory.project_id) || (scope === 'project' && projectId === '') || scope === 'workspace' || scope === 'agent'}
            onClick={() => void run(() => changeMemoryScope(requestAuthenticated, memory.id, scope, scope === 'project' ? Number(projectId) : null))}>Change scope</button>
        </fieldset>
      ) : null}

      {loaded.open_conflicts.length ? (
        <div className="panel-stack" role="group" aria-label="Possible contradictions">
          <h3 className="panel-card-title">Possible contradictions</h3>
          {loaded.open_conflicts.map((c) => {
            const other = c.first?.id === memory.id ? c.second : c.first;
            return (
              <div key={c.id} className="report-item">
                <p>{c.reason}: “{other?.content ?? 'a deleted memory'}”</p>
                <div className="panel-row">
                  <button type="button" className="button-secondary panel-button-sm" disabled={busy || !other}
                    onClick={() => void run(() => resolveConflict(requestAuthenticated, c.id, c.first?.id === memory.id ? 'keep_first' : 'keep_second'))}>Keep this one</button>
                  <button type="button" className="button-secondary panel-button-sm" disabled={busy || !other}
                    onClick={() => void run(() => resolveConflict(requestAuthenticated, c.id, c.first?.id === memory.id ? 'keep_second' : 'keep_first'))}>Keep the other</button>
                  <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(() => resolveConflict(requestAuthenticated, c.id, 'keep_both'))}>Not a conflict</button>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}

      <h3 className="panel-card-title">Sources</h3>
      <SourceList sources={loaded.sources} />

      <h3 className="panel-card-title">Related knowledge</h3>
      {loaded.entities.length === 0 ? <p className="panel-muted">Not linked to any entity.</p> : (
        <div className="panel-row">
          {loaded.entities.map((e) => (
            <button key={e.id} type="button" className="button-secondary panel-button-sm" onClick={() => onOpenEntity(e.id)}>{e.name} <span className="panel-muted">({e.type})</span></button>
          ))}
        </div>
      )}

      <h3 className="panel-card-title">History</h3>
      {loaded.versions.length === 0 ? <p className="panel-muted">Never edited.</p> : (
        <ul className="panel-stack" aria-label="Version history">
          {loaded.versions.map((v) => (
            <li key={v.version} className="report-item">
              <div className="panel-row">
                <strong>v{v.version}</strong><span className="panel-muted">{v.change_reason || 'changed'} · {v.changed_by} · {formatDate(v.created_at)} · {v.certainty}</span>
                {!history ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(() => restoreMemoryVersion(requestAuthenticated, memory.id, v.version))}>Restore this version</button> : null}
              </div>
              <p>{v.content}</p>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
