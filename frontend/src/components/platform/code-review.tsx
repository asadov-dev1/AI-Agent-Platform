'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading, formatDate } from '@/components/ui/panel';
import {
  approveTask, commitTask, editPullRequest, listReviews, preparePullRequest, publishTask, revokeApproval, reviewTask,
  rollbackTask,
} from '@/lib/api/code';
import {
  SEVERITY_ORDER, VERDICT_LABEL, approvalNeeds, countBySeverity, isTaskOpen, reviewMatches, safeHttpUrl, shortSha,
} from '@/lib/code';
import { useAction, useLoader } from '@/lib/use-loader';
import type { CodeProject, CodeTask, Finding, Review, TaskDiff } from '@/types/code';

function FindingList({ findings }: { findings: Finding[] }): ReactElement {
  const ordered = [...findings].sort((a, b) => SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity));
  if (ordered.length === 0) return <Empty>The reviewers found no issues.</Empty>;
  return (
    <ul className="panel-stack" aria-label="Review findings">
      {ordered.map((f, index) => (
        <li key={`${f.rule}:${f.path}:${f.line}:${index}`} className="panel-row">
          <span className={`badge badge-${f.severity === 'critical' || f.severity === 'high' ? 'bad' : f.severity === 'medium' ? 'warn' : 'neutral'}`}>{f.severity}</span>
          <span className="panel-muted">{f.category} · {f.source === 'model' ? 'reviewer agent' : 'static check'}</span>
          <span>{f.message}</span>
          {f.path ? <code>{f.path}{f.line ? `:${f.line}` : ''}</code> : null}
        </li>
      ))}
    </ul>
  );
}

export function ReviewPanel({ task, diff, onChanged }: { task: CodeTask; diff: TaskDiff | null; onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [useModel, setUseModel] = useState(true);
  const [tests, setTests] = useState(false);
  const [upstream, setUpstream] = useState(false);
  const { busy, act } = useAction(setError);
  const reviews = useLoader((req) => listReviews(req, task.id), [task.id, task.updated_at]);
  const latest: Review | undefined = reviews.data?.[0];
  const current = reviewMatches(latest, diff?.diff_sha256);
  const counts = latest ? countBySeverity(latest.findings) : {};

  return (
    <div className="panel-stack">
      <div className="panel-muted">
        An independent reviewer — deterministic security/quality rules plus a separate reviewer agent that never saw the authors&apos; reasoning — examines the diff. You decide what happens next.
      </div>
      <ErrorNote message={error ?? reviews.error} />
      <div className="panel-row" role="group" aria-label="Review options">
        <label className="panel-row"><input type="checkbox" checked={useModel} onChange={(e) => setUseModel(e.target.checked)} /> Reviewer agent</label>
        <label className="panel-row"><input type="checkbox" checked={tests} onChange={(e) => setTests(e.target.checked)} /> Run tests on base and change (regression check)</label>
        <label className="panel-row"><input type="checkbox" checked={upstream} onChange={(e) => setUpstream(e.target.checked)} /> Check upstream conflicts</label>
        <button type="button" className="button-primary panel-button-sm" disabled={busy || !isTaskOpen(task) || !diff || diff.files.length === 0} onClick={() => void act(() => reviewTask(r, task.id, { use_model: useModel, include_tests: tests, check_upstream: upstream })).then(async () => { await reviews.reload(); onChanged(); })}>Review current changes</button>
      </div>
      {reviews.loading && !reviews.data ? <Loading /> : null}
      {latest ? (
        <div className="panel-stack">
          <div className="panel-row">
            <Badge value={latest.verdict === 'clean' ? 'ready' : latest.verdict === 'blocked' ? 'failed' : 'pending'} />
            <strong>{VERDICT_LABEL[latest.verdict]}</strong>
            <span className="panel-muted">
              {SEVERITY_ORDER.filter((s) => counts[s]).map((s) => `${counts[s]} ${s}`).join(' · ') || 'no findings'} · {formatDate(latest.created_at)} · commit {shortSha(latest.head_commit)}
            </span>
          </div>
          {!current && diff ? <div className="state-error" role="status">This review is out of date: the changes differ from what was reviewed. Run a new review before approving.</div> : null}
          <p>{latest.summary}</p>
          <div className="panel-muted">
            Reviewer: {latest.reviewer_model ?? 'static rules only'}{latest.reviewer_note ? ` — ${latest.reviewer_note}` : ''}
            {latest.tests?.head ? ` · tests: change ${latest.tests.head.status}/${latest.tests.head.exit_code ?? '?'}, base ${latest.tests.base?.status}/${latest.tests.base?.exit_code ?? '?'}` : ''}
          </div>
          <FindingList findings={latest.findings} />
        </div>
      ) : reviews.data ? <Empty>No review yet. Run one before approving.</Empty> : null}
    </div>
  );
}

export function ChangesActions({ task, diff, onChanged }: { task: CodeTask; diff: TaskDiff | null; onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [ack, setAck] = useState(false);
  const { busy, act } = useAction(setError);
  const open = isTaskOpen(task);
  const working = task.run_status === 'running';
  const hasChanges = !!diff && (diff.dirty || diff.files.length > 0);

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {working ? <div className="panel-muted" role="status">The agents are working; manual commits and rollbacks are disabled until the run pauses or finishes.</div> : null}
      <div className="panel-row">
        <label className="field-label" htmlFor="commit-message">Commit message</label>
        <input id="commit-message" className="field-control" minLength={3} maxLength={2000} value={message} onChange={(e) => setMessage(e.target.value)} />
        <label className="panel-row"><input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} /> Commit even if blocking or sensitive findings are reported</label>
        <button type="button" className="button-primary panel-button-sm" disabled={busy || !open || working || !diff?.dirty || message.trim().length < 3} onClick={() => void act(() => commitTask(r, task.id, message.trim(), ack)).then((ok) => { if (ok) { setMessage(''); setAck(false); onChanged(); } })}>Commit to task branch</button>
      </div>
      <div className="panel-row" role="group" aria-label="Rollback">
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !open || working || !diff?.dirty} onClick={() => {
          if (window.confirm('Discard all uncommitted changes in this task? Committed work is kept.')) void act(() => rollbackTask(r, task.id, 'uncommitted')).then(onChanged);
        }}>Discard uncommitted changes</button>
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !open || working || !hasChanges} onClick={() => {
          if (window.confirm('Reset this task to its starting point? All changes, including commits, are removed from the task branch.')) void act(() => rollbackTask(r, task.id, 'to_commit', task.base_commit)).then(onChanged);
        }}>Reset task to base commit</button>
      </div>
    </div>
  );
}

export function PublishPanel({ task, project, diff, onChanged }: { task: CodeTask; project: CodeProject; diff: TaskDiff | null; onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [ackSensitive, setAckSensitive] = useState(false);
  const [acceptBlocked, setAcceptBlocked] = useState(false);
  const [title, setTitle] = useState<string | null>(null);
  const [body, setBody] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const reviews = useLoader((req) => listReviews(req, task.id), [task.id, task.updated_at]);
  const latest = reviews.data?.[0];
  const needs = approvalNeeds(latest);
  const head = task.head_commit;
  const pr = task.pull_request;
  const approved = !!task.approved_commit && task.approved_commit === head;
  const clean = !!diff && !diff.dirty;
  const prUrl = safeHttpUrl(pr?.url);
  const open = isTaskOpen(task);
  const hasCommits = !!head && head !== task.base_commit;

  if (task.status === 'published') {
    return <div className="panel-stack"><Badge value="completed" /> <span>Published as a draft pull request.</span> {prUrl ? <a href={prUrl} target="_blank" rel="noopener noreferrer">{prUrl}</a> : null}</div>;
  }

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      <div className="panel-muted">Nothing leaves the platform until you approve a specific commit and publish it. The branch is pushed (never forced) and a draft pull request is opened.</div>
      <Card title="1. Approve this commit">
        {!hasCommits ? <Empty>Commit the changes to the task branch first.</Empty> : (
          <div className="panel-stack">
            <div className="panel-row"><span>Commit</span><code>{shortSha(head)}</code>{approved ? <Badge value="approved" /> : <Badge value="pending" />}{approved ? <span className="panel-muted">approved {task.approved_at ? formatDate(task.approved_at) : ''}</span> : null}</div>
            {!clean ? <div className="state-error" role="status">There are uncommitted changes. Commit or discard them before approving.</div> : null}
            {needs.sensitive ? <label className="panel-row"><input type="checkbox" checked={ackSensitive} onChange={(e) => setAckSensitive(e.target.checked)} /> I reviewed the changes to sensitive files (CI, build, dependencies, auth, migrations)</label> : null}
            {needs.blocking ? <label className="panel-row"><input type="checkbox" checked={acceptBlocked} onChange={(e) => setAcceptBlocked(e.target.checked)} /> I accept the critical/high findings in the review</label> : null}
            <div className="panel-row">
              <button type="button" className="button-primary panel-button-sm" disabled={busy || !open || !clean || approved || !head || (needs.sensitive && !ackSensitive) || (needs.blocking && !acceptBlocked)} onClick={() => head && void act(() => approveTask(r, task.id, head, ackSensitive, acceptBlocked)).then(onChanged)}>Approve commit {shortSha(head)}</button>
              {approved ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => revokeApproval(r, task.id)).then(onChanged)}>Revoke approval</button> : null}
            </div>
            {!reviewMatches(latest, diff?.diff_sha256) ? <span className="panel-muted">Approval needs a review of the current changes (Review tab).</span> : null}
          </div>
        )}
      </Card>
      <Card title="2. Pull request">
        {!pr ? (
          <button type="button" className="button-secondary panel-button-sm" disabled={busy || !open || !hasCommits || !clean} onClick={() => void act(() => preparePullRequest(r, task.id)).then(onChanged)}>Prepare pull request</button>
        ) : (
          <div className="panel-stack">
            <label className="field-label" htmlFor="pr-title">Title</label>
            <input id="pr-title" className="field-control" maxLength={250} value={title ?? pr.title ?? ''} onChange={(e) => setTitle(e.target.value)} />
            <label className="field-label" htmlFor="pr-body">Description</label>
            <textarea id="pr-body" className="field-control panel-textarea" maxLength={20000} value={body ?? pr.body ?? ''} onChange={(e) => setBody(e.target.value)} />
            <div className="panel-muted">Into {project.default_branch} from {pr.head} on {project.host}/{project.repo_path}</div>
            {pr.error ? <div className="state-error" role="alert">{pr.error}</div> : null}
            <button type="button" className="button-secondary panel-button-sm" disabled={busy || !open} onClick={() => void act(() => editPullRequest(r, task.id, (title ?? pr.title ?? '').trim(), body ?? pr.body ?? '')).then(onChanged)}>Save pull request text</button>
          </div>
        )}
      </Card>
      <Card title="3. Publish">
        {!project.can_push ? <div className="panel-muted">This repository was connected without an account that can push, so it cannot be published from here. The branch and diff stay available.</div> : null}
        <button type="button" className="button-primary panel-button-sm" disabled={busy || !open || !approved || !pr || !project.can_push || !head} onClick={() => {
          if (head && window.confirm(`Push branch ${task.branch} to ${project.host}/${project.repo_path} and open a draft pull request?`)) void act(() => publishTask(r, task.id, head)).then(onChanged);
        }}>Push branch and open draft pull request</button>
      </Card>
    </div>
  );
}
