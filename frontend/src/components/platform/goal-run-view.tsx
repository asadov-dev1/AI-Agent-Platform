'use client';

import type { ReactElement } from 'react';

import type { RunDecision, WorkflowRun } from '@/types/platform';
import { Badge, formatDate } from '@/components/ui/panel';

function describe(d: RunDecision): string {
  switch (d.kind) {
    case 'plan': return `Planned ${String(d.steps)} steps${d.rationale ? ` — ${d.rationale}` : ''}${d.memory_hits ? ` (used ${String(d.memory_hits)} project memories)` : ''}`;
    case 'plan_failed': return `Planning failed: ${String(d.error)}`;
    case 'delegation': return `Delegated "${d.step}" to ${d.agent_id}${d.reason ? ` — ${d.reason}` : ''}${d.reviewed ? ' (critic review required)' : ''}`;
    case 'review': return `Critic ${d.outcome} "${d.step}" (round ${String(d.round)}, ${String(d.tool_calls)} tool calls checked)${d.feedback ? `: ${d.feedback}` : ''}`;
    case 'budget_stop': return `Stopped: ${String(d.reason)}`;
    case 'step_failed': return `Step "${d.step}" failed: ${String(d.error)}`;
    case 'resume': return `Resumed; reused ${(d.reused_steps as string[]).join(', ')} without re-running`;
    case 'memory_saved': return 'Saved the outcome to project memory';
    default: return d.kind;
  }
}

/** Plan, live progress, budget use and decision log of an autonomous run. */
export function GoalRunView({ run }: { run: WorkflowRun }): ReactElement {
  const steps = run.definition?.steps ?? [];
  const results = new Map(run.step_results.map((s) => [s.id, s]));
  const budget = run.budget;
  const pct = budget ? Math.min(100, Math.round((run.total_tokens / budget.max_tokens) * 100)) : 0;
  return (
    <div className="panel-stack">
      <div className="panel-row">
        <strong>Goal run #{run.id}</strong><Badge value={run.status} />
        <span className="panel-muted">{formatDate(run.created_at)} · ${run.cost_usd}</span>
      </div>
      <div>{run.goal}</div>
      {budget ? (
        <div className="panel-stack">
          <progress value={pct} max={100} aria-label="Token budget used" />
          <span className="panel-muted">
            {run.total_tokens.toLocaleString()} of {budget.max_tokens.toLocaleString()} tokens · deadline {formatDate(run.deadline_at)} · up to {budget.max_revisions} revision(s) per reviewed step
          </span>
        </div>
      ) : null}
      {steps.length === 0 && (run.status === 'queued' || run.status === 'running')
        ? <span className="panel-muted">Planning…</span> : null}
      <ol className="panel-stack" aria-label="Execution plan">
        {steps.map((step) => {
          const result = results.get(step.id);
          return (
            <li key={step.id} className="panel-row">
              <Badge value={result?.status ?? 'pending'} />
              <strong>{step.name || step.id}</strong>
              <span className="panel-muted">
                {step.agent_id}{step.depends_on.length ? ` · after ${step.depends_on.join(', ')}` : ''}
                {result?.tokens ? ` · ${result.tokens} tokens` : ''}
              </span>
              {result?.review ? <Badge value={`review: ${result.review.outcome}`} /> : step.review ? <span className="panel-muted">review pending</span> : null}
              {result?.revisions ? <span className="panel-muted">{result.revisions} revision(s)</span> : null}
              {result?.error ? <span className="state-error">{result.error}</span> : null}
            </li>
          );
        })}
      </ol>
      {run.error ? <div className="state-error">{run.error}</div> : null}
      {run.output ? <pre className="panel-pre">{run.output}</pre> : null}
      {run.decisions.length > 0 ? (
        <details>
          <summary>Decisions ({run.decisions.length})</summary>
          <ul className="panel-stack">
            {run.decisions.map((d, index) => (
              <li key={`${d.at}-${index}`} className="panel-muted">{formatDate(d.at)} — {describe(d)}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
