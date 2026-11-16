'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import {
  cancelEvaluationRun, createSuite, deleteSuite, getLeaderboard, listEvaluationRuns, listSuites, startEvaluation,
} from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import type { EvaluationCase } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage } from '@/components/ui/panel';

const EXAMPLE = JSON.stringify(
  [
    { name: 'capital', input: 'What is the capital of France?', expected_contains: ['Paris'], forbidden_contains: [], rubric: null },
    { name: 'tone', input: 'Greet the user.', expected_contains: [], forbidden_contains: [], rubric: 'The reply is polite and brief.' },
  ],
  null,
  2,
);

export function EvaluationsPanel({ agentOptions, modelOptions }: {
  agentOptions: { id: string; label: string }[];
  modelOptions: string[];
}): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [cases, setCases] = useState(EXAMPLE);
  const [selected, setSelected] = useState<number | null>(null);
  const [agentId, setAgentId] = useState(agentOptions[0]?.id ?? 'general_agent');
  const [model, setModel] = useState('');
  const { busy, act } = useAction(setError);
  const suites = useLoader((req) => listSuites(req));
  const runs = useLoader((req) => listEvaluationRuns(req, selected ?? undefined), [selected], 3000);
  const board = useLoader((req) => (selected ? getLeaderboard(req, selected) : Promise.resolve([])), [selected, runs.data?.length]);

  const create = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    let parsed: EvaluationCase[];
    try { parsed = JSON.parse(cases) as EvaluationCase[]; if (!Array.isArray(parsed)) throw new Error('Cases must be a JSON array.'); }
    catch (caught) { setError(caught instanceof Error ? caught.message : 'Invalid JSON.'); return; }
    if (await act(() => createSuite(r, name, '', parsed))) { setName(''); await suites.reload(); }
  };

  return (
    <PanelPage title="Evaluations" description="Score agents and models against a fixed set of test cases, then compare them on the leaderboard.">
      <ErrorNote message={error ?? suites.error ?? runs.error} />
      <Card title="New suite">
        <form className="panel-stack" onSubmit={(e) => void create(e)}>
          <label className="field-label" htmlFor="suite-name">Name</label>
          <input id="suite-name" className="field-control" required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
          <label className="field-label" htmlFor="suite-cases">Cases (JSON array)</label>
          <textarea id="suite-cases" className="field-control panel-textarea panel-mono" style={{ minHeight: '11rem' }} value={cases} onChange={(e) => setCases(e.target.value)} spellCheck={false} />
          <span className="panel-muted">Each case needs expected_contains, forbidden_contains and/or a rubric (judged 0–1 by a model).</span>
          <button type="submit" className="button-primary panel-button-sm" disabled={busy || !name.trim()}>Create suite</button>
        </form>
      </Card>

      <Card title="Suites">
        <div className="panel-row">
          <label className="visually-hidden" htmlFor="eval-agent">Agent to evaluate</label>
          <select id="eval-agent" className="field-control" style={{ width: 'auto' }} value={agentId} onChange={(e) => setAgentId(e.target.value)}>
            {agentOptions.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
          </select>
          <label className="visually-hidden" htmlFor="eval-model">Model</label>
          <select id="eval-model" className="field-control" style={{ width: 'auto' }} value={model} onChange={(e) => setModel(e.target.value)}>
            <option value="">Default model</option>
            {modelOptions.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </div>
        {suites.loading && !suites.data ? <Loading /> : null}
        {suites.data && suites.data.length === 0 ? <Empty>No suites yet.</Empty> : null}
        {suites.data?.map((s) => (
          <div key={s.id} className="panel-row">
            <strong>{s.name}</strong><span className="panel-muted">{s.cases.length} cases</span>
            <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void act(() => startEvaluation(r, s.id, agentId, model || null)).then(() => { setSelected(s.id); return runs.reload(); })}>Run</button>
            <button type="button" className="button-quiet panel-button-sm" onClick={() => setSelected(selected === s.id ? null : s.id)}>{selected === s.id ? 'Show all' : 'Results'}</button>
            <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => { if (window.confirm(`Delete ${s.name} and its runs?`)) void act(() => deleteSuite(r, s.id)).then(() => { if (selected === s.id) setSelected(null); return suites.reload(); }); }}>Delete</button>
          </div>
        ))}
      </Card>

      {selected ? (
        <Card title="Leaderboard (best run per agent and model)">
          {board.data && board.data.length === 0 ? <Empty>No completed runs yet.</Empty> : null}
          {board.data && board.data.length > 0 ? (
            <div className="table-scroll"><table className="data-table">
              <thead><tr><th>#</th><th>Agent</th><th>Model</th><th>Score</th><th>Passed</th><th>Avg latency</th><th>Tokens</th><th>Cost</th></tr></thead>
              <tbody>{board.data.map((e) => (
                <tr key={e.run_id}><td>{e.rank}</td><td>{e.agent_id}</td><td className="panel-mono">{e.model}</td><td>{(e.score * 100).toFixed(1)}%</td><td>{e.passed_cases}/{e.total_cases}</td><td>{e.avg_latency_ms ?? '—'} ms</td><td>{e.total_tokens}</td><td>${e.cost_usd}</td></tr>
              ))}</tbody>
            </table></div>
          ) : null}
        </Card>
      ) : null}

      <Card title="Runs">
        {runs.data && runs.data.length === 0 ? <Empty>No runs yet.</Empty> : null}
        {runs.data?.map((run) => (
          <div key={run.id} className="panel-stack">
            <div className="panel-row">
              <strong>Run #{run.id}</strong><Badge value={run.status} /><span className="panel-muted">{run.agent_id} · {run.model}</span>
              {run.score !== null ? <span>{(run.score * 100).toFixed(1)}% ({run.passed_cases}/{run.total_cases})</span> : <span className="panel-muted">{run.results.length}/{run.total_cases} cases</span>}
              {run.status === 'queued' || run.status === 'running'
                ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => cancelEvaluationRun(r, run.id)).then(() => runs.reload())}>Cancel</button> : null}
            </div>
            {run.error ? <div className="state-error">{run.error}</div> : null}
            {run.results.map((c) => (
              <div key={c.name} className="panel-row"><Badge value={c.passed ? 'completed' : 'failed'} /><span>{c.name}</span><span className="panel-muted">{(c.score * 100).toFixed(0)}%{c.judge_reason ? ` · ${c.judge_reason}` : ''}{c.error ? ` · ${c.error}` : ''}</span></div>
            ))}
          </div>
        ))}
      </Card>
    </PanelPage>
  );
}
