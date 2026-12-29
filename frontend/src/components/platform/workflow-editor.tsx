'use client';

import { useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactElement } from 'react';

import type { ConditionOp, StepCondition, WorkflowStepDef, WorkflowStepResult } from '@/types/platform';

export interface EditorAgent { agent_id: string; display_name: string }

const NODE_W = 200;
const NODE_H = 72;
const OPS: ConditionOp[] = ['contains', 'not_contains', 'equals', 'not_equals', 'is_empty', 'not_empty'];
const STATUS_COLOR: Record<string, string> = {
  pending: 'var(--foreground-muted)', running: 'var(--info)', completed: 'var(--success)', failed: 'var(--danger)', skipped: 'var(--warning)',
};

/** Steps without a stored position are laid out in dependency columns. */
export function withLayout(steps: WorkflowStepDef[]): WorkflowStepDef[] {
  const depth: Record<string, number> = {};
  const resolve = (s: WorkflowStepDef, seen: Set<string>): number => {
    if (depth[s.id] !== undefined) return depth[s.id];
    if (seen.has(s.id)) return 0;
    seen.add(s.id);
    const d = s.depends_on.length
      ? 1 + Math.max(...s.depends_on.map((id) => { const dep = steps.find((x) => x.id === id); return dep ? resolve(dep, seen) : 0; }))
      : 0;
    depth[s.id] = d;
    return d;
  };
  const rows: Record<number, number> = {};
  return steps.map((s) => {
    if (s.position) return s;
    const col = resolve(s, new Set());
    const row = rows[col] ?? 0;
    rows[col] = row + 1;
    return { ...s, position: { x: 40 + col * 280, y: 30 + row * 110 } };
  });
}

function reaches(steps: WorkflowStepDef[], from: string, target: string): boolean {
  // True when ``target`` is (transitively) upstream of ``from`` via depends_on.
  const stack = [from];
  const seen = new Set<string>();
  while (stack.length) {
    const id = stack.pop() as string;
    if (id === target) return true;
    if (seen.has(id)) continue;
    seen.add(id);
    steps.find((s) => s.id === id)?.depends_on.forEach((d) => stack.push(d));
  }
  return false;
}

interface Props {
  steps: WorkflowStepDef[];
  onChange?: (steps: WorkflowStepDef[]) => void;
  agents: EditorAgent[];
  results?: WorkflowStepResult[];
  readOnly?: boolean;
}

function ConditionFields({ cond, sources, onChange, label }: {
  cond: StepCondition; sources: string[]; onChange: (c: StepCondition) => void; label: string;
}): ReactElement {
  return (
    <div className="panel-row" role="group" aria-label={label}>
      <select className="field-control" aria-label={`${label} source`} value={cond.source} onChange={(e) => onChange({ ...cond, source: e.target.value })}>
        {sources.map((s) => <option key={s} value={s}>{s}</option>)}
      </select>
      <select className="field-control" aria-label={`${label} operator`} value={cond.op} onChange={(e) => onChange({ ...cond, op: e.target.value as ConditionOp })}>
        {OPS.map((o) => <option key={o} value={o}>{o.replace('_', ' ')}</option>)}
      </select>
      {cond.op !== 'is_empty' && cond.op !== 'not_empty'
        ? <input className="field-control" aria-label={`${label} value`} maxLength={500} value={cond.value} onChange={(e) => onChange({ ...cond, value: e.target.value })} />
        : null}
    </div>
  );
}

export function WorkflowEditor({ steps, onChange, agents, results, readOnly = false }: Props): ReactElement {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [connectFrom, setConnectFrom] = useState<string | null>(null);
  const drag = useRef<{ id: string; dx: number; dy: number } | null>(null);
  const laid = useMemo(() => withLayout(steps), [steps]);
  const status = useMemo(() => Object.fromEntries((results ?? []).map((r) => [r.id, r])), [results]);
  const selected = laid.find((s) => s.id === selectedId) ?? null;
  const emit = (next: WorkflowStepDef[]) => onChange?.(next);
  const patch = (id: string, change: Partial<WorkflowStepDef>) =>
    emit(laid.map((s) => (s.id === id ? { ...s, ...change } : s)));

  const width = Math.max(720, ...laid.map((s) => (s.position?.x ?? 0) + NODE_W + 60));
  const height = Math.max(320, ...laid.map((s) => (s.position?.y ?? 0) + NODE_H + 60));

  const addNode = () => {
    let n = laid.length + 1;
    while (laid.some((s) => s.id === `step_${n}`)) n += 1;
    const id = `step_${n}`;
    const last = laid[laid.length - 1]?.position;
    emit([...laid, {
      id, name: `Step ${n}`, agent_id: agents[0]?.agent_id ?? 'general_agent', prompt: '{{input}}', depends_on: [],
      position: { x: (last?.x ?? 0) + 30, y: (last?.y ?? 0) + 110 },
    }]);
    setSelectedId(id);
  };
  const removeNode = (id: string) => {
    emit(laid.filter((s) => s.id !== id).map((s) => ({ ...s, depends_on: s.depends_on.filter((d) => d !== id) })));
    setSelectedId(null);
  };
  const connect = (from: string, to: string) => {
    const target = laid.find((s) => s.id === to);
    if (!target || from === to || target.depends_on.includes(from) || reaches(laid, from, to)) return;
    patch(to, { depends_on: [...target.depends_on, from] });
  };
  const disconnect = (from: string, to: string) => {
    const target = laid.find((s) => s.id === to);
    if (target) patch(to, { depends_on: target.depends_on.filter((d) => d !== from) });
  };

  const onDown = (e: ReactPointerEvent<HTMLDivElement>, s: WorkflowStepDef) => {
    setSelectedId(s.id);
    if (readOnly || !s.position) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { id: s.id, dx: e.clientX - s.position.x, dy: e.clientY - s.position.y };
  };
  const onMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    patch(d.id, { position: { x: Math.max(0, Math.round(e.clientX - d.dx)), y: Math.max(0, Math.round(e.clientY - d.dy)) } });
  };

  const edges = laid.flatMap((s) => s.depends_on.map((dep) => ({ from: dep, to: s.id })));
  const pos = (id: string) => laid.find((s) => s.id === id)?.position ?? { x: 0, y: 0 };
  const sourcesFor = (s: WorkflowStepDef) => ['input', ...s.depends_on.map((d) => `steps.${d}.output`)];

  return (
    <div className="panel-stack">
      {!readOnly ? (
        <div className="panel-row">
          <button type="button" className="button-secondary panel-button-sm" onClick={addNode} disabled={laid.length >= 50}>+ Add step</button>
          <span className="panel-muted">
            {connectFrom ? `Connecting from “${connectFrom}” — click another step’s left dot.` : 'Drag steps to move. Click a right dot, then a left dot, to connect. Click a line to remove it.'}
          </span>
          {connectFrom ? <button type="button" className="button-quiet panel-button-sm" onClick={() => setConnectFrom(null)}>Cancel connect</button> : null}
        </div>
      ) : null}
      <div style={{ overflow: 'auto', maxHeight: '28rem', border: '1px solid var(--border)', borderRadius: 8 }}>
        <div
          role="application"
          aria-label="Workflow canvas"
          style={{ position: 'relative', width, height, touchAction: 'none' }}
          onPointerMove={onMove}
          onPointerUp={() => { drag.current = null; }}
          onPointerCancel={() => { drag.current = null; }}
        >
          <svg width={width} height={height} style={{ position: 'absolute', inset: 0 }}>
            <defs><marker id="wf-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="var(--border-hover)" /></marker></defs>
            {edges.map(({ from, to }) => {
              const a = pos(from); const b = pos(to);
              const x1 = a.x + NODE_W; const y1 = a.y + NODE_H / 2; const x2 = b.x; const y2 = b.y + NODE_H / 2;
              const mid = Math.max(40, (x2 - x1) / 2);
              return (
                <g key={`${from}->${to}`}>
                  <path d={`M${x1},${y1} C${x1 + mid},${y1} ${x2 - mid},${y2} ${x2},${y2}`} fill="none" stroke="var(--border-hover)" strokeWidth={2} markerEnd="url(#wf-arrow)" />
                  {!readOnly ? (
                    <path d={`M${x1},${y1} C${x1 + mid},${y1} ${x2 - mid},${y2} ${x2},${y2}`} fill="none" stroke="transparent" strokeWidth={14} style={{ cursor: 'pointer' }} onClick={() => disconnect(from, to)}>
                      <title>Remove connection {from} → {to}</title>
                    </path>
                  ) : null}
                </g>
              );
            })}
          </svg>
          {laid.map((s) => {
            const res = status[s.id];
            const color = res ? STATUS_COLOR[res.status] : (selectedId === s.id ? 'var(--accent)' : 'var(--border-strong)');
            return (
              <div
                key={s.id}
                onPointerDown={(e) => onDown(e, s)}
                style={{
                  position: 'absolute', left: s.position?.x, top: s.position?.y, width: NODE_W, height: NODE_H,
                  border: `2px solid ${color}`, borderRadius: 8, background: 'var(--surface)', padding: '6px 10px',
                  cursor: readOnly ? 'pointer' : 'grab', userSelect: 'none', boxSizing: 'border-box', overflow: 'hidden',
                }}
              >
                <strong style={{ display: 'block', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.name || s.id}</strong>
                <span className="panel-muted" style={{ fontSize: 12 }}>
                  {s.agent_id}{s.requires_approval ? ' · approval' : ''}{s.when ? ' · if' : ''}{s.loop ? ' · loop' : ''}{s.retries ? ` · ↻${s.retries}` : ''}{s.on_error === 'continue' ? ' · continue' : ''}
                </span>
                {res ? <div style={{ fontSize: 12, color }}>{res.status}{res.iterations && res.iterations > 1 ? ` ×${res.iterations}` : ''}{res.latency_ms ? ` · ${res.latency_ms} ms` : ''}</div> : null}
                {!readOnly ? (
                  <>
                    <button type="button" aria-label={`Connect into ${s.id}`} onPointerDown={(e) => e.stopPropagation()}
                      onClick={() => { if (connectFrom) { connect(connectFrom, s.id); setConnectFrom(null); } }}
                      style={{ position: 'absolute', left: -7, top: NODE_H / 2 - 7, width: 14, height: 14, borderRadius: 7, border: '2px solid var(--border-hover)', background: connectFrom && connectFrom !== s.id ? 'var(--accent)' : 'var(--foreground-soft)', padding: 0, cursor: 'pointer' }} />
                    <button type="button" aria-label={`Connect from ${s.id}`} onPointerDown={(e) => e.stopPropagation()}
                      onClick={() => setConnectFrom(connectFrom === s.id ? null : s.id)}
                      style={{ position: 'absolute', right: -7, top: NODE_H / 2 - 7, width: 14, height: 14, borderRadius: 7, border: '2px solid var(--border-hover)', background: connectFrom === s.id ? 'var(--accent)' : 'var(--foreground-soft)', padding: 0, cursor: 'pointer' }} />
                  </>
                ) : null}
              </div>
            );
          })}
        </div>
      </div>

      {selected && readOnly ? (
        <div className="panel-stack">
          <strong>{selected.name || selected.id}</strong>
          {status[selected.id] ? (
            <>
              <div className="panel-muted">
                {status[selected.id].status}{status[selected.id].skip_reason ? ` (${status[selected.id].skip_reason})` : ''}
                {status[selected.id].attempts ? ` · ${status[selected.id].attempts} retr${status[selected.id].attempts === 1 ? 'y' : 'ies'}` : ''}
                {status[selected.id].iterations ? ` · ${status[selected.id].iterations} iteration(s)${status[selected.id].loop_exhausted ? ' (limit reached)' : ''}` : ''}
                {` · ${status[selected.id].tokens} tokens`}
              </div>
              {status[selected.id].error ? <div className="state-error">{status[selected.id].error}</div> : null}
              {status[selected.id].output ? <pre className="panel-pre">{status[selected.id].output}</pre> : null}
            </>
          ) : <span className="panel-muted">No result yet.</span>}
        </div>
      ) : null}

      {selected && !readOnly ? (
        <div className="panel-stack" aria-label={`Configure ${selected.id}`}>
          <div className="panel-row">
            <strong>Step “{selected.id}”</strong>
            <button type="button" className="button-quiet panel-button-sm" onClick={() => removeNode(selected.id)}>Delete step</button>
          </div>
          <label className="field-label" htmlFor="wfe-name">Name</label>
          <input id="wfe-name" className="field-control" maxLength={120} value={selected.name ?? ''} onChange={(e) => patch(selected.id, { name: e.target.value })} />
          <label className="field-label" htmlFor="wfe-agent">Agent</label>
          <select id="wfe-agent" className="field-control" value={selected.agent_id} onChange={(e) => patch(selected.id, { agent_id: e.target.value })}>
            {!agents.some((a) => a.agent_id === selected.agent_id) ? <option value={selected.agent_id}>{selected.agent_id}</option> : null}
            {agents.map((a) => <option key={a.agent_id} value={a.agent_id}>{a.display_name}</option>)}
          </select>
          <label className="field-label" htmlFor="wfe-prompt">Prompt (use {'{{input}}'} and {'{{steps.<id>.output}}'} of connected steps)</label>
          <textarea id="wfe-prompt" className="field-control panel-textarea" maxLength={4000} value={selected.prompt} onChange={(e) => patch(selected.id, { prompt: e.target.value })} />
          <div className="panel-muted">Runs after: {selected.depends_on.length ? selected.depends_on.join(', ') : 'nothing (starts immediately, in parallel with other roots)'}</div>

          <label className="panel-row"><input type="checkbox" checked={!!selected.when} onChange={(e) => patch(selected.id, { when: e.target.checked ? { source: 'input', op: 'contains', value: '' } : null })} /> Only run when (branch)</label>
          {selected.when ? <ConditionFields label="Run condition" cond={selected.when} sources={sourcesFor(selected)} onChange={(c) => patch(selected.id, { when: c })} /> : null}

          <label className="panel-row"><input type="checkbox" checked={!!selected.loop} onChange={(e) => patch(selected.id, { loop: e.target.checked ? { until: { source: 'output', op: 'contains', value: '' }, max_iterations: 3 } : null })} /> Loop until condition on own output</label>
          {selected.loop ? (
            <div className="panel-row">
              <ConditionFields label="Loop exit" cond={selected.loop.until} sources={['output']} onChange={(c) => patch(selected.id, { loop: { ...selected.loop!, until: c } })} />
              <label className="panel-muted" htmlFor="wfe-iter">max iterations</label>
              <input id="wfe-iter" className="field-control" type="number" min={2} max={5} style={{ width: '5rem' }} value={selected.loop.max_iterations} onChange={(e) => patch(selected.id, { loop: { ...selected.loop!, max_iterations: Math.min(5, Math.max(2, Number(e.target.value) || 2)) } })} />
            </div>
          ) : null}

          <div className="panel-row">
            <label className="panel-muted" htmlFor="wfe-retries">Retries</label>
            <input id="wfe-retries" className="field-control" type="number" min={0} max={3} style={{ width: '5rem' }} value={selected.retries ?? 0} onChange={(e) => patch(selected.id, { retries: Math.min(3, Math.max(0, Number(e.target.value) || 0)) })} />
            <label className="panel-muted" htmlFor="wfe-onerr">On error</label>
            <select id="wfe-onerr" className="field-control" style={{ width: 'auto' }} value={selected.on_error ?? 'fail'} onChange={(e) => patch(selected.id, { on_error: e.target.value as 'fail' | 'continue' })}>
              <option value="fail">fail the run</option>
              <option value="continue">continue with empty output</option>
            </select>
          </div>

          <label className="panel-row"><input type="checkbox" checked={!!selected.requires_approval} onChange={(e) => patch(selected.id, { requires_approval: e.target.checked })} /> Wait for my approval before this step starts</label>

          <label className="panel-row"><input type="checkbox" checked={!!selected.review} onChange={(e) => patch(selected.id, { review: e.target.checked ? { criteria: '', max_revisions: 1 } : null })} /> Independent review of the output</label>
          {selected.review ? (
            <input className="field-control" aria-label="Review criteria" placeholder="Acceptance criteria" maxLength={1000} value={selected.review.criteria} onChange={(e) => patch(selected.id, { review: { ...selected.review!, criteria: e.target.value } })} />
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
