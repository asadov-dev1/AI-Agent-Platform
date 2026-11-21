'use client';

import { useCallback, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { GoalRunView } from '@/components/platform/goal-run-view';
import { FileBrowser } from '@/components/platform/code-browser';
import { DiffViewer } from '@/components/platform/code-diff';
import { ChangesActions, PublishPanel, ReviewPanel } from '@/components/platform/code-review';
import { TerminalPanel } from '@/components/platform/code-terminal';
import { Badge, Card, Empty, ErrorNote, Loading, formatDate, tabListKeys } from '@/components/ui/panel';
import { getAgents } from '@/lib/api/catalog';
import {
  createCodeTask, deleteTaskFile, discardTask, getCodeTask, listCodeTasks, taskDiff, taskFile, taskTree, writeTaskFile,
} from '@/lib/api/code';
import { getWorkflowRun, listApprovals } from '@/lib/api/platform';
import { agentsWorking, isRunLive, isTaskOpen, shortSha } from '@/lib/code';
import { useGoalRunActions } from '@/lib/use-goal-run-actions';
import { useAction, useLoader } from '@/lib/use-loader';
import type { CodeProject, CodeTask, CodeTaskKind } from '@/types/code';

type Tab = 'agents' | 'files' | 'changes' | 'terminal' | 'review' | 'publish';

const KINDS: { value: CodeTaskKind; label: string }[] = [
  { value: 'change', label: 'Implement a change or feature' },
  { value: 'bugfix', label: 'Debug and fix a bug' },
  { value: 'refactor', label: 'Refactor (behaviour unchanged)' },
  { value: 'optimize', label: 'Optimize performance' },
  { value: 'document', label: 'Write documentation / docstrings' },
  { value: 'explain', label: 'Explain the code (read-only)' },
];

export function NewTaskForm({ project, onCreated }: { project: CodeProject; onCreated: (id: number) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [kind, setKind] = useState<CodeTaskKind>('change');
  const [agents, setAgents] = useState(true);
  const [reviewPlan, setReviewPlan] = useState(true);
  const { busy, act } = useAction(setError);
  const ready = project.status === 'ready';

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    let createdId: number | null = null;
    const ok = await act(async () => {
      const created = await createCodeTask(r, {
        code_project_id: project.id, title: title.trim(), description: description.trim(), kind,
        start_agents: agents, require_plan_approval: reviewPlan,
      });
      createdId = created.id;
    });
    if (ok && createdId !== null) { setTitle(''); setDescription(''); onCreated(createdId); }
  };

  return (
    <Card title="New coding task">
      <form className="panel-stack" onSubmit={(e) => void submit(e)}>
        <ErrorNote message={error} />
        <label className="field-label" htmlFor="task-title">Title</label>
        <input id="task-title" className="field-control" required minLength={3} maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
        <label className="field-label" htmlFor="task-description">What should be done?</label>
        <textarea id="task-description" className="field-control panel-textarea" required minLength={8} maxLength={6000} value={description} onChange={(e) => setDescription(e.target.value)} />
        <label className="field-label" htmlFor="task-kind">Kind of work</label>
        <select id="task-kind" className="field-control" value={kind} onChange={(e) => setKind(e.target.value as CodeTaskKind)}>
          {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
        </select>
        <label className="panel-row"><input type="checkbox" checked={agents} onChange={(e) => setAgents(e.target.checked)} /> Let the coding agents (architect → engineer → tester) do the work</label>
        {agents ? <label className="panel-row"><input type="checkbox" checked={reviewPlan} onChange={(e) => setReviewPlan(e.target.checked)} /> Let me review the plan before the agents start</label> : null}
        <div className="panel-muted">The work happens on a new branch in an isolated worktree; nothing is pushed anywhere without your approval.</div>
        <button type="submit" className="button-primary panel-button-sm" disabled={busy || !ready || title.trim().length < 3 || description.trim().length < 8}>{agents ? 'Start task' : 'Create branch for manual work'}</button>
        {!ready ? <span className="panel-muted">The repository must finish cloning first.</span> : null}
      </form>
    </Card>
  );
}

function AgentsTab({ task, onChanged }: { task: CodeTask; onChanged: () => void }): ReactElement {
  const [error, setError] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const runId = task.run_id;
  const live = isRunLive(task);
  const run = useLoader(async (req) => (runId ? getWorkflowRun(req, runId) : null), [runId, task.status], live ? 2500 : undefined);
  const pending = useLoader((req) => listApprovals(req, 'pending'), [task.id], live ? 5000 : undefined);
  const agents = useLoader((req) => getAgents(req));
  const reload = async () => { await Promise.all([run.reload(), pending.reload()]); onChanged(); };
  const actionsFor = useGoalRunActions(act, busy, reload);
  if (runId === null) return <Empty>This task has no agent run. Edit the files yourself in the Files tab.</Empty>;
  if (!run.data) return run.error ? <ErrorNote message={run.error} /> : <Loading />;
  const pendingIds = pending.data ? new Set(pending.data.map((a) => a.id)) : null;
  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {task.summary ? <Card title="Agents' summary"><p style={{ whiteSpace: 'pre-wrap' }}>{task.summary}</p></Card> : null}
      <GoalRunView
        run={run.data}
        agents={agents.data ?? []}
        actions={actionsFor(run.data)}
        approvalExpired={run.data.status === 'planned' && pendingIds != null && run.data.config?.plan_approval_id != null ? !pendingIds.has(run.data.config.plan_approval_id) : false}
      />
    </div>
  );
}

export function TaskView({ taskId, project, onClose, onChanged }: { taskId: number; project: CodeProject; onClose: () => void; onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab | null>(null);
  const [version, setVersion] = useState(0);
  const { busy, act } = useAction(setError);
  const [lastLive, setLastLive] = useState(false);
  const detail = useLoader(async (req) => {
    const task = await getCodeTask(req, taskId);
    setLastLive(isRunLive(task));
    return task;
  }, [taskId, version], lastLive ? 3000 : 8000);
  const task = detail.data;
  const diff = useLoader(async (req) => (task ? taskDiff(req, taskId) : null), [taskId, task?.updated_at, task?.head_commit, version], undefined);
  const bump = useCallback(() => { setVersion((v) => v + 1); onChanged(); }, [onChanged]);

  const loadDir = useCallback((path: string) => taskTree(r, taskId, path), [r, taskId]);
  const loadFile = useCallback((path: string) => taskFile(r, taskId, path), [r, taskId]);

  if (detail.loading && !task) return <Loading />;
  if (!task) return <ErrorNote message={detail.error ?? 'Task not found.'} />;
  const open = isTaskOpen(task);
  const working = agentsWorking(task);
  const active: Tab = tab ?? (task.run_id ? 'agents' : 'files');
  const tabs: { id: Tab; label: string }[] = [
    { id: 'agents', label: task.run_id ? (isRunLive(task) ? 'Agents (live)' : 'Agents') : 'Agents' },
    { id: 'files', label: 'Files' },
    { id: 'changes', label: `Changes${diff.data ? ` (${diff.data.files.length})` : ''}` },
    { id: 'terminal', label: 'Terminal' },
    { id: 'review', label: 'Review' },
    { id: 'publish', label: 'Approve & publish' },
  ];

  return (
    <Card title={task.title} actions={<button type="button" className="button-quiet panel-button-sm" onClick={onClose}>Close</button>}>
      <ErrorNote message={error ?? detail.error} />
      <div className="panel-row">
        <Badge value={task.status} />
        {task.run_status && task.run_status !== task.status ? <span className="panel-muted">agents: {task.run_status}</span> : null}
        {task.review_verdict ? <Badge value={task.review_verdict === 'clean' ? 'ready' : task.review_verdict === 'blocked' ? 'failed' : 'pending'} /> : null}
        <span className="panel-muted">branch <code>{task.branch}</code> · base {shortSha(task.base_commit)} · head {shortSha(task.head_commit)}{task.dirty ? ' · uncommitted changes' : ''} · {formatDate(task.created_at)}</span>
      </div>
      <div>{task.description}</div>
      {task.error ? <div className="state-error" role="alert">{task.error}</div> : null}

      <div role="tablist" onKeyDown={tabListKeys} aria-label="Task views" className="panel-row">
        {tabs.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={active === t.id} className={active === t.id ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
      </div>

      <div role="tabpanel" aria-label={tabs.find((t) => t.id === active)?.label}>
        {active === 'agents' ? <AgentsTab task={task} onChanged={bump} /> : null}
        {active === 'files' ? (
          <FileBrowser
            loadDir={loadDir} loadFile={loadFile} refreshKey={version + (task.head_commit ? task.head_commit.length : 0) + (task.updated_at ? new Date(task.updated_at).getTime() % 1000 : 0)}
            saveFile={open && !working ? (path, content) => writeTaskFile(r, taskId, path, content) : undefined}
            deleteFile={open && !working ? (path) => deleteTaskFile(r, taskId, path) : undefined}
            readOnlyReason={!open ? 'This task is closed.' : working ? 'The agents are editing this worktree right now; editing is disabled until the run pauses or finishes.' : undefined}
            onChanged={bump}
          />
        ) : null}
        {active === 'changes' ? (
          <div className="panel-stack">
            {diff.loading && !diff.data ? <Loading /> : null}
            <ErrorNote message={diff.error} />
            {diff.data ? <DiffViewer diff={diff.data} /> : null}
            <ChangesActions task={task} diff={diff.data} onChanged={bump} />
          </div>
        ) : null}
        {active === 'terminal' ? <TerminalPanel taskId={task.id} editable={open} refreshKey={version} /> : null}
        {active === 'review' ? <ReviewPanel task={task} diff={diff.data} onChanged={bump} /> : null}
        {active === 'publish' ? <PublishPanel task={task} project={project} diff={diff.data} onChanged={bump} /> : null}
      </div>

      <div className="panel-row" role="group" aria-label="Task actions">
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !open || isRunLive(task)} title={isRunLive(task) ? 'Cancel the agents’ run first' : undefined} onClick={() => {
          if (window.confirm('Discard this task? Its branch and worktree are deleted. Anything already pushed stays on the remote.')) void act(() => discardTask(r, task.id)).then(() => { onClose(); onChanged(); });
        }}>Discard task</button>
      </div>
    </Card>
  );
}

export function TaskList({ project, selected, onSelect, reloadKey }: { project: CodeProject; selected: number | null; onSelect: (id: number) => void; reloadKey: number }): ReactElement {
  const tasks = useLoader((req) => listCodeTasks(req, project.id), [project.id, reloadKey], 5000);
  const items = tasks.data ?? [];
  return (
    <Card title="Tasks">
      <ErrorNote message={tasks.error} />
      {tasks.loading && !tasks.data ? <Loading /> : null}
      {tasks.data && items.length === 0 ? <Empty>No tasks yet. Describe a change above and the agents will work on a separate branch.</Empty> : null}
      <ul className="panel-stack" aria-label="Coding tasks">
        {items.map((t) => (
          <li key={t.id} className="panel-row">
            <button type="button" className="button-quiet panel-button-sm" aria-current={selected === t.id} onClick={() => onSelect(t.id)}>{t.title}</button>
            <Badge value={t.status} />
            {t.run_status && t.run_status !== t.status ? <span className="panel-muted">agents {t.run_status}</span> : null}
            <span className="panel-muted">{formatDate(t.created_at)}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}
