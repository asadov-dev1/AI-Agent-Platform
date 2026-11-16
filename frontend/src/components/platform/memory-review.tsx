'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import { archiveMemory, listConflicts, listStale, resolveConflict } from '@/lib/api/memory';
import { useAction, useLoader } from '@/lib/use-loader';
import type { MemoryItem } from '@/types/memory';
import { CertaintyBadge, memoryMeta } from '@/components/platform/memory-ui';

function Side({ memory, label }: { memory: MemoryItem | null; label: string }): ReactElement {
  return (
    <div className="report-item" style={{ flex: 1, minWidth: '14rem' }}>
      <strong>{label}</strong>
      {memory ? (
        <>
          <p>{memory.content}</p>
          <div className="panel-row"><CertaintyBadge certainty={memory.certainty} /><span className="panel-muted">{memoryMeta(memory)} · {formatDate(memory.created_at)}</span></div>
        </>
      ) : <p className="panel-muted">This memory was deleted.</p>}
    </div>
  );
}

/** Contradictions to decide and memories that have gone stale. */
export function MemoryReview({ onChanged }: { onChanged: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const conflicts = useLoader((r) => listConflicts(r));
  const stale = useLoader((r) => listStale(r));
  const { busy, act } = useAction(setError);

  const resolve = async (id: number, resolution: 'keep_first' | 'keep_second' | 'keep_both') => {
    setError(null);
    if (await act(() => resolveConflict(requestAuthenticated, id, resolution))) { await conflicts.reload(); onChanged(); }
  };
  const archive = async (id: number) => {
    setError(null);
    if (await act(() => archiveMemory(requestAuthenticated, id))) { await stale.reload(); onChanged(); }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? conflicts.error ?? stale.error} />
      <Card title="Possible contradictions">
        <p className="panel-muted">Two memories that seem to disagree. Nothing changes until you decide; the memory you do not keep is retained as history, not deleted.</p>
        {conflicts.loading && !conflicts.data ? <Loading /> : null}
        {conflicts.data && conflicts.data.length === 0 ? <Empty>No contradictions to review.</Empty> : null}
        {conflicts.data?.map((c) => (
          <div key={c.id} className="panel-stack" role="group" aria-label={`Contradiction: ${c.reason}`}>
            <p><strong>{c.reason}</strong> <span className="panel-muted">· detected {formatDate(c.detected_at)}</span></p>
            <div className="panel-row" style={{ alignItems: 'stretch' }}><Side memory={c.first} label="Memory A" /><Side memory={c.second} label="Memory B" /></div>
            <div className="panel-row">
              <button type="button" className="button-secondary panel-button-sm" disabled={busy || !c.first || !c.second} onClick={() => void resolve(c.id, 'keep_first')}>Keep A</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy || !c.first || !c.second} onClick={() => void resolve(c.id, 'keep_second')}>Keep B</button>
              <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void resolve(c.id, 'keep_both')}>Both are fine</button>
            </div>
          </div>
        ))}
      </Card>
      <Card title="Possibly outdated">
        <p className="panel-muted">Not updated or used for a long time, given how quickly this kind of memory ages. Preferences and decisions are never listed.</p>
        {stale.loading && !stale.data ? <Loading /> : null}
        {stale.data && stale.data.length === 0 ? <Empty>Nothing looks outdated.</Empty> : null}
        {stale.data?.map((m) => (
          <div key={m.id} className="panel-row">
            <span style={{ flex: 1 }}>{m.content}</span>
            <span className="panel-muted">updated {formatDate(m.updated_at)}</span>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void archive(m.id)} aria-label={`Archive memory: ${m.content.slice(0, 40)}`}>Archive</button>
          </div>
        ))}
      </Card>
    </div>
  );
}
