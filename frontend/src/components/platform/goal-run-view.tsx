'use client';

import type { ReactElement } from 'react';

import type { AgentCatalogEntry } from '@/types/api';
import type { RunDecision, WorkflowRun, WorkflowStepDef } from '@/types/platform';
import { Badge, formatDate } from '@/components/ui/panel';
import { GoalPlanEditor } from '@/components/platform/goal-plan-editor';
import { isFinished, isLive, summarizeAgentActivity } from '@/lib/goal-plan';

export interface GoalRunActions {
  busy: boolean;
  onCancel: () => void;
  onPause: () => void;
  onResume: () => void;
  onRetry: () => void;
  onSavePlan: (steps: WorkflowStepDef[]) => Promise<boolean>;
  onApprovePlan: () => Promise<unknown>;
  onRejectPlan: (reason: string) => Promise<unknown>;
}

interface Conflict { topic: string; resolution: string; basis: string }

export function describeDecision(d: RunDecision): string {
  switch (d.kind) {
    case 'plan': return `Planned ${String(d.steps)} steps${d.rationale ? ` — ${d.rationale}` : ''}${d.memory_hits ? ` (used ${String(d.memory_hits)} project memories)` : ''}`;
    case 'plan_failed': return `Planning failed: ${String(d.error)}`;
    case 'plan_awaiting_approval': return 'Plan ready — waiting for your approval';
    case 'plan_edited': return `You edited the plan (${String(d.steps)} steps)`;
    case 'plan_approved': return 'You approved the plan';
    case 'plan_rejected': return `You rejected the plan${d.reason ? `: ${String(d.reason)}` : ''}`;
    case 'delegation': return `Delegated "${d.step}" to ${d.agent_id}${d.reason ? ` — ${d.reason}` : ''}${d.reviewed ? ' (critic review required)' : ''}`;
    case 'redelegation': return `"${d.step}" moved from ${String(d.from_agent)} to ${String(d.to_agent)} after ${d.cause === 'review_rejected' ? 'the reviewer kept rejecting it' : 'a failure'}: ${String(d.error)}`;
    case 'routing': return `Routed "${d.step}" to model ${String(d.model)} — ${String(d.reason)}`;
    case 'model_fallback': return `Model ${String(d.failed_model)} unavailable (${String(d.reason)}); ${String(d.next_model)} served the call`;
    case 'context_compressed': return `Context for "${d.step}" compressed to fit the token budget (${(d.sections as string[]).join(', ')})`;
    case 'verification': return d.outcome === 'passed'
      ? 'Final output verified against the goal requirements'
      : d.outcome === 'skipped' ? `Verification skipped (${String(d.reason)})`
      : d.outcome === 'unmet' ? `Verification found ${String(d.unmet)} unmet requirement(s); remediation started`
      : d.outcome === 'failed' ? `Verification failed: ${String(d.unmet)} requirement(s) still unmet`
      : `Verification: ${String(d.outcome)}`;
    case 'review': {
      const who = d.critic === 'fallback' ? 'Fallback critic' : d.critic === 'critic' ? `Critic (${String(d.critic_model ?? 'separate model')})` : 'Critic';
      return `${who} ${d.outcome} "${d.step}" (round ${String(d.round)}, ${String(d.tool_calls)} tool calls checked)${d.feedback ? `: ${d.feedback}` : ''}${d.note ? ` [${String(d.note)}]` : ''}`;
    }
    case 'merge': return d.outcome === 'merged'
      ? `Merged ${(d.branches as string[]).join(', ')} — ${(d.conflicts as unknown[]).length} conflict(s), ${String(d.unresolved)} unresolved`
      : `Merge skipped for ${(d.branches as string[]).join(', ')}; branch outputs kept as-is`;
    case 'budget_stop': return `Stopped: ${String(d.reason)}`;
    case 'step_failed': return `Step "${d.step}" failed: ${String(d.error)}`;
    case 'paused': return `Paused${Array.isArray(d.completed) && d.completed.length ? `; kept ${(d.completed as string[]).join(', ')}` : ''}`;
    case 'resumed': return 'Resumed';
    case 'resume': return `Continued; reused ${(d.reused_steps as string[]).join(', ')} without re-running`;
    case 'retry': return 'Retried with a fresh allowance';
    case 'memory_saved': return 'Saved the outcome to project memory';
    case 'recovered': {
      const interrupted = (d.interrupted as string[] | undefined) ?? [];
      const exhausted = (d.exhausted as string[] | undefined) ?? [];
      return `Recovered after a worker failure${interrupted.length ? `; re-running interrupted ${interrupted.join(', ')}` : ''}${exhausted.length ? `; gave up on ${exhausted.join(', ')}` : ''}`;
    }
    case 'checkpoint': return `Checkpoint: ${String(d.done)} of ${String(d.total)} steps done${(d.failed as string[] | undefined)?.length ? `; failed ${(d.failed as string[]).join(', ')}` : ''}`;
    case 'step_retry': return `Retrying "${d.step}" (attempt ${String(d.attempt)}): ${String(d.error)}`;
    case 'cancelled': return 'You cancelled the run';
    case 'job_ended': return `Execution ended (${String(d.status)}): ${String(d.error)}`;
    case 'plan_invalid': return `Plan rejected before execution: ${String(d.error)}`;
    case 'partial_completion': return `Completed without failed step(s): ${(d.failed_steps as string[]).join(', ')}`;
    case 'step_awaiting_approval': return `Paused before "${d.step}" — waiting for your approval`;
    case 'step_decided': return `You ${d.approved ? 'approved' : 'rejected'} "${d.step}"`;
    case 'step_approved': return `"${d.step}" started after your approval`;
    case 'step_rejected': return `"${d.step}" not run: you rejected it`;
    case 'operations_replayed': return `"${d.step}" reused ${String((d.operations as unknown[] | undefined)?.length ?? 0)} completed action(s) (${((d.tools as string[] | undefined) ?? []).join(', ')}) instead of repeating them`;
    case 'operation_uncertain': return `"${d.step}" has ${String((d.operations as unknown[] | undefined)?.length ?? 0)} action(s) with an uncertain outcome (${((d.tools as string[] | undefined) ?? []).join(', ')}); they were not repeated and need your confirmation`;
    default: return d.kind;
  }
}

/** Steps a parked run waits on for a human decision, or '' when none. */
export function awaitingApproval(run: WorkflowRun): string {
  return (run.config?.awaiting_approval ?? []).join(', ');
}

function Controls({ run, actions }: { run: WorkflowRun; actions: GoalRunActions }): ReactElement | null {
  const { busy } = actions;
  const button = (label: string, onClick: () => void, primary = false) => (
    <button type="button" className={`${primary ? 'button-primary' : 'button-secondary'} panel-button-sm`} disabled={busy} onClick={onClick}>{label}</button>
  );
  return (
    <div className="panel-row" role="group" aria-label={`Controls for goal run ${run.id}`}>
      {run.status === 'running' && !run.pause_requested ? button('Pause', actions.onPause) : null}
      {run.status === 'running' && run.pause_requested ? <span className="panel-muted">Pausing after the current steps finish…</span> : null}
      {run.status === 'queued' ? button('Pause', actions.onPause) : null}
      {run.status === 'paused' && awaitingApproval(run)
        ? <span className="panel-muted" role="status">Waiting for your approval of {awaitingApproval(run)} — decide it under Approvals</span>
        : run.status === 'paused' ? button('Resume', actions.onResume, true) : null}
      {run.status === 'failed' ? button('Retry (keeps finished steps)', actions.onRetry, true) : null}
      {!isFinished(run) ? button('Cancel run', actions.onCancel) : null}
    </div>
  );
}

function AgentActivityTable({ run }: { run: WorkflowRun }): ReactElement | null {
  const rows = summarizeAgentActivity(run);
  if (rows.length === 0) return null;
  return (
    <div className="table-scroll"><table className="data-table" aria-label="Agent activity">
      <thead>
        <tr><th scope="col">Agent</th><th scope="col">Steps</th><th scope="col">Done</th><th scope="col">Failed</th><th scope="col">Tokens</th><th scope="col">Avg time</th><th scope="col">Critic ✓ / ✗</th></tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.agent_id}>
            <th scope="row">{row.agent_id}{row.handedOffTo ? ` (+${row.handedOffTo} handed over)` : ''}</th>
            <td>{row.steps}{row.running ? ` (${row.running} running)` : ''}</td>
            <td>{row.completed}</td>
            <td>{row.failed}</td>
            <td>{row.tokens.toLocaleString()}</td>
            <td>{row.avgLatencyMs == null ? '—' : `${(row.avgLatencyMs / 1000).toFixed(1)} s`}</td>
            <td>{row.reviewsPassed} / {row.reviewsRejected}</td>
          </tr>
        ))}
      </tbody>
    </table></div>
  );
}

/** Plan, approval, live progress, agent activity, history and result of an autonomous run. */
export function GoalRunView({ run, agents, actions, approvalExpired }: {
  run: WorkflowRun;
  agents: AgentCatalogEntry[];
  actions: GoalRunActions;
  approvalExpired?: boolean;
}): ReactElement {
  const steps = run.definition?.steps ?? [];
  const results = new Map(run.step_results.map((s) => [s.id, s]));
  const budget = run.budget;
  const done = steps.filter((s) => results.get(s.id)?.status === 'completed').length;
  const tokenPct = budget ? Math.min(100, Math.round((run.total_tokens / budget.max_tokens) * 100)) : 0;
  const merge = run.decisions.filter((d) => d.kind === 'merge' && d.outcome === 'merged').at(-1);
  const conflicts = (merge?.conflicts ?? []) as Conflict[];

  return (
    <div className="panel-stack">
      <div className="panel-row">
        <strong>Goal run #{run.id}</strong><Badge value={run.status} />{run.partial ? <Badge value="partial" /> : null}
        <span className="panel-muted">{formatDate(run.created_at)} · ${run.cost_usd}{run.attempt > 0 ? ` · attempt ${run.attempt + 1}` : ''}</span>
      </div>
      <div>{run.goal}</div>
      <Controls run={run} actions={actions} />

      {budget ? (
        <div className="panel-stack">
          <progress value={tokenPct} max={100} aria-label="Token budget used" />
          <span className="panel-muted">
            {run.total_tokens.toLocaleString()} of {budget.max_tokens.toLocaleString()} tokens
            {budget.max_cost_usd != null ? ` · cost limit $${budget.max_cost_usd}` : ''}
            {run.status === 'paused' ? ` · ${run.config?.seconds_left ?? '—'} s of time left` : ` · deadline ${formatDate(run.deadline_at)}`}
            {run.config?.critic_model ? ` · critic ${run.config.critic_model}` : ''}
          </span>
        </div>
      ) : null}

      {steps.length === 0 && isLive(run) ? <span className="panel-muted" role="status">Planning…</span> : null}

      {run.status === 'planned' && run.definition ? (
        <GoalPlanEditor
          key={`${run.id}-${run.config?.plan_approval_id ?? 0}`}
          runId={run.id}
          initial={steps}
          agents={agents}
          maxRevisions={budget?.max_revisions ?? 1}
          busy={actions.busy}
          approvalExpired={approvalExpired}
          onSave={actions.onSavePlan}
          onApprove={actions.onApprovePlan}
          onReject={actions.onRejectPlan}
        />
      ) : (
        <>
          {steps.length > 0 ? (
            <div className="panel-stack">
              <progress value={done} max={steps.length} aria-label="Steps completed" />
              <span className="panel-muted" role="status">{done} of {steps.length} steps completed</span>
            </div>
          ) : null}
          <ol className="panel-stack" aria-label="Execution plan">
            {steps.map((step) => {
              const result = results.get(step.id);
              return (
                <li key={step.id} className="panel-stack">
                  <div className="panel-row">
                    <Badge value={result?.status ?? 'pending'} />
                    <strong>{step.name || step.id}</strong>
                    <span className="panel-muted">
                      {result?.agent_id ?? step.agent_id}{step.depends_on.length ? ` · after ${step.depends_on.join(', ')}` : ' · starts immediately'}
                      {result?.tokens ? ` · ${result.tokens} tokens` : ''}
                    </span>
                    {result?.review ? <Badge value={`review: ${result.review.outcome}`} /> : step.review ? <span className="panel-muted">review pending</span> : null}
                    {result?.review?.critic === 'fallback' ? <span className="panel-muted">(fallback critic)</span> : null}
                    {result?.revisions ? <span className="panel-muted">{result.revisions} revision(s)</span> : null}
                    {step.requires_approval ? <Badge value={`approval: ${result?.approval ?? 'required'}`} /> : null}
                    {result?.recoveries ? <span className="panel-muted">re-run after {result.recoveries} interruption(s)</span> : null}
                    {result?.replayed_operations ? <span className="panel-muted">{result.replayed_operations} completed action(s) reused</span> : null}
                    {result?.uncertain_operations?.length ? <span className="state-error">{result.uncertain_operations.length} action(s) with uncertain outcome · <a href={`/operations#op-${result.uncertain_operations[0]}`}>Review</a></span> : null}
                    {result?.skip_reason ? <span className="panel-muted">skipped: {result.skip_reason}</span> : null}
                    {result?.error ? <span className="state-error">{result.error}</span> : null}
                  </div>
                  {result?.output ? (
                    <details>
                      <summary>Output of {step.name || step.id}</summary>
                      <pre className="panel-pre">{result.output}</pre>
                    </details>
                  ) : null}
                </li>
              );
            })}
          </ol>
        </>
      )}

      <AgentActivityTable run={run} />

      {run.error ? <div className="state-error" role="alert">{run.error}</div> : null}
      {run.output ? (
        <div className="panel-stack">
          <h3 className="panel-card-title">Result</h3>
          <pre className="panel-pre">{run.output}</pre>
          {conflicts.length > 0 ? (
            <div className="panel-stack">
              <strong>Conflicts between agents ({conflicts.length})</strong>
              <ul>
                {conflicts.map((c, index) => (
                  <li key={`${c.topic}-${index}`}>
                    {c.topic}: {c.resolution} <Badge value={c.basis === 'evidence' ? 'resolved by evidence' : 'unresolved'} />
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}

      {run.decisions.length > 0 ? (
        <details>
          <summary>Execution history ({run.decisions.length})</summary>
          <ol className="panel-stack" aria-label="Execution history">
            {run.decisions.map((d, index) => (
              <li key={`${d.at}-${index}`} className="panel-muted">{formatDate(d.at)} — {describeDecision(d)}</li>
            ))}
          </ol>
        </details>
      ) : null}
    </div>
  );
}
