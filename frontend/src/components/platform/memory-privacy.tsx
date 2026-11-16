'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Card, ErrorNote, Loading } from '@/components/ui/panel';
import { consolidate, deleteAllMemories, exportMemories, getSettings, ingest, updateSettings } from '@/lib/api/memory';
import { useAction, useLoader } from '@/lib/use-loader';
import type { IngestSource } from '@/types/memory';

const SOURCES: Array<[IngestSource, string]> = [
  ['goal_run', 'Goal run'], ['research', 'Research session'], ['conversation', 'Conversation'],
  ['file', 'File'], ['code_project', 'Repository'],
];

/** Privacy, retention, export and housekeeping controls. */
export function MemoryPrivacy({ onChanged }: { onChanged: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [source, setSource] = useState<IngestSource>('goal_run');
  const [sourceId, setSourceId] = useState('');
  const [ttl, setTtl] = useState('');
  const [retention, setRetention] = useState('');
  const settings = useLoader((r) => getSettings(r));
  const { busy, act } = useAction(setError);
  const data = settings.data;

  const save = async (patch: Parameters<typeof updateSettings>[1]) => {
    setError(null); setNotice(null);
    if (await act(() => updateSettings(requestAuthenticated, patch))) { await settings.reload(); onChanged(); }
  };
  const download = async () => {
    setError(null); setNotice(null);
    await act(async () => {
      const payload = await exportMemories(requestAuthenticated);
      const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url; link.download = 'memory-export.json'; link.click();
      URL.revokeObjectURL(url);
      setNotice('Export downloaded.');
    });
  };
  const learn = async (event: FormEvent) => {
    event.preventDefault();
    const id = Number(sourceId);
    if (!Number.isInteger(id) || id < 1) return;
    setError(null); setNotice(null);
    if (await act(() => ingest(requestAuthenticated, source, id))) setNotice('Queued. New memories appear in the library when the job finishes.');
  };
  const forget = async (includeGraph: boolean) => {
    const what = includeGraph ? 'all memories and the knowledge graph' : 'all memories (the knowledge graph is kept)';
    if (!window.confirm(`Delete ${what}? This cannot be undone.`)) return;
    setError(null); setNotice(null);
    if (await act(() => deleteAllMemories(requestAuthenticated, includeGraph))) { setNotice('Deleted.'); onChanged(); }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? settings.error} />
      {notice ? <div role="status" className="panel-muted">{notice}</div> : null}
      <Card title="Privacy and retention">
        {!data ? <Loading /> : (
          <div className="panel-stack">
            <label className="panel-row">
              <input type="checkbox" checked={data.enabled} disabled={busy} onChange={(e) => void save({ enabled: e.target.checked })} />
              <span>Use memory: agents may recall and save memories for me</span>
            </label>
            <label className="panel-row">
              <input type="checkbox" checked={data.auto_extract} disabled={busy || !data.enabled} onChange={(e) => void save({ auto_extract: e.target.checked })} />
              <span>Learn automatically from finished goal runs and research (uses the model provider)</span>
            </label>
            <p className="panel-muted">Memories are private to you. Project memories are recalled only in that project; agent memories only by that agent. Nothing is shared with other users.</p>
            <div className="panel-row">
              <label className="field-label" htmlFor="ttl">Short-term memory lasts (hours)</label>
              <input id="ttl" className="field-control" style={{ width: '6rem' }} inputMode="numeric" value={ttl} placeholder={String(data.short_term_ttl_hours ?? data.effective_short_term_ttl_hours)} onChange={(e) => setTtl(e.target.value.replace(/\D/g, ''))} />
              <button type="button" className="button-secondary panel-button-sm" disabled={busy || !ttl || Number(ttl) < 1} onClick={() => void save({ short_term_ttl_hours: Number(ttl) }).then(() => setTtl(''))}>Set</button>
              {data.short_term_ttl_hours ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void save({ clear_short_term_ttl: true })}>Use default</button> : null}
            </div>
            <div className="panel-row">
              <label className="field-label" htmlFor="retention">Archive episodic memories after (days)</label>
              <input id="retention" className="field-control" style={{ width: '6rem' }} inputMode="numeric" value={retention} placeholder={data.episodic_retention_days ? String(data.episodic_retention_days) : 'never'} onChange={(e) => setRetention(e.target.value.replace(/\D/g, ''))} />
              <button type="button" className="button-secondary panel-button-sm" disabled={busy || !retention || Number(retention) < 1} onClick={() => void save({ episodic_retention_days: Number(retention) }).then(() => setRetention(''))}>Set</button>
              {data.episodic_retention_days ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void save({ clear_episodic_retention: true })}>Keep forever</button> : null}
            </div>
            <p className="panel-muted">Retention archives rather than deletes: archived memories are no longer recalled but can be restored from the library.</p>
          </div>
        )}
      </Card>

      <Card title="Learn from finished work">
        <form className="panel-row" onSubmit={(e) => void learn(e)}>
          <label className="visually-hidden" htmlFor="ingest-source">Source type</label>
          <select id="ingest-source" className="field-control" style={{ width: 'auto' }} value={source} onChange={(e) => setSource(e.target.value as IngestSource)}>
            {SOURCES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <label className="visually-hidden" htmlFor="ingest-id">Source id</label>
          <input id="ingest-id" className="field-control" style={{ width: '8rem' }} inputMode="numeric" placeholder="id" value={sourceId} onChange={(e) => setSourceId(e.target.value.replace(/\D/g, ''))} />
          <button type="submit" className="button-secondary panel-button-sm" disabled={busy || !sourceId}>Extract memories</button>
        </form>
        <div className="panel-row">
          <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => { setError(null); setNotice(null); void act(() => consolidate(requestAuthenticated)).then((ok) => { if (ok) setNotice('Consolidation queued: expired memories are archived, duplicates merged and contradictions flagged.'); }); }}>Consolidate memory</button>
        </div>
      </Card>

      <Card title="Your data">
        <div className="panel-row">
          <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void download()}>Export everything (JSON)</button>
          <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void forget(false)}>Delete all memories</button>
          <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void forget(true)}>Forget everything (memories and graph)</button>
        </div>
        <p className="panel-muted">The export includes every memory with its history and sources, and the knowledge graph with its evidence.</p>
      </Card>
    </div>
  );
}
