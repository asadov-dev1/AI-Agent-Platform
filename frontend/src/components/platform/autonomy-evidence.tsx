'use client';

import { useState, type ReactElement } from 'react';

import { Badge, Card, Empty, ErrorNote, Loading, formatDate } from '@/components/ui/panel';
import { listWorkflowRuns } from '@/lib/api/platform';
import { fallbackCount, reviewEntries, routingEntries, verificationRounds } from '@/lib/autonomy';
import { summarizeAgentActivity } from '@/lib/goal-plan';
import { useLoader } from '@/lib/use-loader';
import type { WorkflowRun } from '@/types/platform';

export function RunEvidence({ run }: { run: WorkflowRun }): ReactElement {
  const rounds = verificationRounds(run.decisions);
  const reviews = reviewEntries(run.decisions);
  const routing = routingEntries(run.decisions);
  const activity = summarizeAgentActivity(run);
  const fallbacks = fallbackCount(run.decisions);
  return (
    <div className="panel-stack">
      <div className="panel-row"><strong>Run #{run.id}</strong><Badge value={run.status} /><span className="panel-muted">{formatDate(run.created_at)} · ${run.cost_usd}</span></div>
      <p>{run.goal}</p>
      {run.error ? <div className="state-error" role="alert">{run.error}</div> : null}

      <h3 className="panel-card-title">Evidence</h3>
      {rounds.length === 0 ? <Empty>No verification was recorded for this run.</Empty> : rounds.map((round) => (
        <div key={round.round} className="panel-stack">
          <div className="panel-row"><strong>Verification round {round.round}</strong><Badge value={round.outcome === 'passed' ? 'verified' : round.outcome} /></div>
          <ul className="panel-stack" aria-label={`Requirements, round ${round.round}`}>
            {round.requirements.map((req, i) => (
              <li key={i} className="panel-card">
                <div className="panel-row"><Badge value={req.met ? 'verified' : 'unsupported'} /><span>{req.requirement}</span></div>
                {req.met ? <span className="panel-muted">Evidence ({req.evidence_type}): {req.evidence}</span> : <span className="panel-muted">Gap: {req.gap}</span>}
              </li>
            ))}
          </ul>
        </div>
      ))}

      <h3 className="panel-card-title">Reviews</h3>
      {reviews.length === 0 ? <Empty>No independent reviews were required.</Empty> : (
        <ul className="panel-stack" aria-label="Reviews">
          {reviews.map((rv, i) => (
            <li key={i} className="panel-row"><Badge value={rv.outcome} /><span>“{rv.step}”, round {rv.round}{rv.feedback ? ` — ${rv.feedback}` : ''}</span></li>
          ))}
        </ul>
      )}

      <h3 className="panel-card-title">Agent activity</h3>
      <ul className="panel-stack" aria-label="Agent activity">
        {activity.map((a) => (
          <li key={a.agent_id} className="panel-muted">
            {a.agent_id}: {a.completed} completed, {a.failed} failed, {a.tokens.toLocaleString()} tokens{a.avgLatencyMs !== null ? `, ${a.avgLatencyMs} ms avg` : ''}
          </li>
        ))}
      </ul>
      {routing.length || fallbacks ? (
        <span className="panel-muted">
          Models: {routing.map((x) => `${x.step}→${x.model}`).join(', ') || 'default'}{fallbacks ? ` · ${fallbacks} fallback(s)` : ''}
        </span>
      ) : null}
    </div>
  );
}

export function EvidenceSection(): ReactElement {
  const runs = useLoader((req) => listWorkflowRuns(req, undefined, 'goal'), [], 5000);
  const [selected, setSelected] = useState<number | null>(null);
  const run = runs.data?.find((x) => x.id === selected) ?? runs.data?.[0] ?? null;
  return (
    <Card title="Agent activity, evidence and reviews">
      <div className="panel-stack">
        <ErrorNote message={runs.error} />
        {runs.loading && !runs.data ? <Loading /> : null}
        {runs.data && runs.data.length === 0 ? <Empty>No goal runs yet.</Empty> : null}
        {runs.data && runs.data.length > 0 ? (
          <>
            <label className="field-label" htmlFor="evidence-run">Run</label>
            <select id="evidence-run" className="field-control" value={run?.id ?? ''} onChange={(e) => setSelected(Number(e.target.value))}>
              {runs.data.map((x) => <option key={x.id} value={x.id}>#{x.id} · {(x.goal ?? '').slice(0, 60)} ({x.status})</option>)}
            </select>
            {run ? <RunEvidence run={run} /> : null}
          </>
        ) : null}
      </div>
    </Card>
  );
}
