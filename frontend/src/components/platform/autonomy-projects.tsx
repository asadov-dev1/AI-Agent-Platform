'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading, formatDate } from '@/components/ui/panel';
import {
  createAutonomousProject, getAutonomousProject, listAutonomousProjects, milestoneAction, projectAction,
  updateProjectBudget,
} from '@/lib/api/autonomy';
import { listProjects } from '@/lib/api/workspaces';
import { milestoneNeedsAction, slugify, validateMilestones } from '@/lib/autonomy';
import { useAction, useLoader } from '@/lib/use-loader';
import type { AutonomousProjectDetail, Milestone, MilestoneInput } from '@/types/autonomy';

const blank = (): MilestoneInput => ({ id: '', title: '', goal: '', depends_on: [], requires_approval: false });

function NewProjectForm({ onCreated }: { onCreated: (id: number) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const projects = useLoader((req) => listProjects(req, { limit: 100 }));
  const [title, setTitle] = useState('');
  const [objective, setObjective] = useState('');
  const [projectId, setProjectId] = useState('');
  const [maxTokens, setMaxTokens] = useState('');
  const [maxCost, setMaxCost] = useState('');
  const [reviewPlans, setReviewPlans] = useState(true);
  const [milestones, setMilestones] = useState<MilestoneInput[]>([blank()]);

  const prepared = milestones.map((m) => ({ ...m, id: m.id || slugify(m.title, []) }));
  const problem = validateMilestones(prepared);

  const patch = (index: number, change: Partial<MilestoneInput>) =>
    setMilestones((list) => list.map((m, i) => (i === index ? { ...m, ...change } : m)));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    const taken: string[] = [];
    const named = milestones.map((m) => {
      const id = m.id || slugify(m.title, taken);
      taken.push(id);
      return { ...m, id };
    });
    const budget: { max_tokens?: number; max_cost_usd?: number } = {};
    if (maxTokens.trim()) budget.max_tokens = Number(maxTokens);
    if (maxCost.trim()) budget.max_cost_usd = Number(maxCost);
    let created = 0;
    const ok = await act(async () => {
      const result = await createAutonomousProject(r, {
        title: title.trim(), objective: objective.trim(), project_id: projectId ? Number(projectId) : null,
        milestones: named, budget, require_plan_approval: reviewPlans,
      });
      created = result.id;
    });
    if (ok) onCreated(created);
  };

  return (
    <Card title="New autonomous project">
      <form className="panel-stack" onSubmit={(e) => void submit(e)}>
        <ErrorNote message={error} />
        <label className="field-label" htmlFor="ap-title">Title</label>
        <input id="ap-title" className="field-control" required maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
        <label className="field-label" htmlFor="ap-objective">Objective</label>
        <textarea id="ap-objective" className="field-control panel-textarea" required minLength={8} maxLength={2000} value={objective} onChange={(e) => setObjective(e.target.value)} />
        <label className="field-label" htmlFor="ap-project">Workspace project (shares its memory)</label>
        <select id="ap-project" className="field-control" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
          <option value="">No project</option>
          {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <fieldset className="panel-stack">
          <legend className="field-label">Milestones</legend>
          {milestones.map((m, index) => (
            <div key={index} className="panel-stack panel-card">
              <label className="field-label" htmlFor={`ms-${index}-title`}>Milestone {index + 1} title</label>
              <input id={`ms-${index}-title`} className="field-control" required maxLength={120} value={m.title} onChange={(e) => patch(index, { title: e.target.value })} />
              <label className="field-label" htmlFor={`ms-${index}-goal`}>Goal</label>
              <textarea id={`ms-${index}-goal`} className="field-control panel-textarea" required minLength={8} maxLength={2000} value={m.goal} onChange={(e) => patch(index, { goal: e.target.value })} />
              {index > 0 ? (
                <div role="group" aria-label={`Milestone ${index + 1} depends on`} className="panel-row">
                  {milestones.slice(0, index).map((prior, p) => {
                    const priorId = prior.id || slugify(prior.title, []);
                    return (
                      <label key={p} className="panel-row">
                        <input type="checkbox" checked={m.depends_on.includes(priorId)} onChange={(e) => {
                          const on = e.target.checked;
                          patch(index, { depends_on: on ? [...m.depends_on, priorId] : m.depends_on.filter((d) => d !== priorId) });
                        }} />
                        after “{prior.title || `milestone ${p + 1}`}”
                      </label>
                    );
                  })}
                </div>
              ) : null}
              <label className="panel-row">
                <input type="checkbox" checked={m.requires_approval} onChange={(e) => patch(index, { requires_approval: e.target.checked })} />
                I must approve this milestone before it starts
              </label>
              {milestones.length > 1 ? (
                <button type="button" className="button-secondary panel-button-sm" onClick={() => setMilestones((l) => l.filter((_, i) => i !== index))}>Remove milestone</button>
              ) : null}
            </div>
          ))}
          <button type="button" className="button-secondary panel-button-sm" onClick={() => setMilestones((l) => [...l, blank()])}>Add milestone</button>
        </fieldset>
        <label className="field-label" htmlFor="ap-tokens">Project token budget (optional)</label>
        <input id="ap-tokens" className="field-control" type="number" min={1000} value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} />
        <label className="field-label" htmlFor="ap-cost">Project cost limit in USD (optional)</label>
        <input id="ap-cost" className="field-control" type="number" min={0.01} step={0.01} value={maxCost} onChange={(e) => setMaxCost(e.target.value)} />
        <label className="panel-row">
          <input type="checkbox" checked={reviewPlans} onChange={(e) => setReviewPlans(e.target.checked)} />
          Let me review each milestone’s plan before it runs
        </label>
        {problem && milestones.some((m) => m.goal || m.title) ? <div className="state-error" role="alert">{problem}</div> : null}
        <button type="submit" className="button-primary" disabled={busy || problem !== null}>Start project</button>
      </form>
    </Card>
  );
}

function MilestoneRow({ m, busy, onAction }: {
  m: Milestone; busy: boolean; onAction: (a: 'approve' | 'reject' | 'retry' | 'skip') => void;
}): ReactElement {
  return (
    <li className="panel-stack panel-card">
      <div className="panel-row">
        <strong>{m.title}</strong><Badge value={m.status} />
        {m.run_id ? <span className="panel-muted">run #{m.run_id}{m.run_status ? ` (${m.run_status})` : ''}</span> : null}
        {m.attempts > 0 ? <span className="panel-muted">retried {m.attempts}×</span> : null}
      </div>
      {m.depends_on.length ? <span className="panel-muted">after: {m.depends_on.join(', ')}</span> : null}
      {m.error ? <div className="state-error" role="alert">{m.error}</div> : null}
      {m.summary ? <details><summary>Result</summary><p>{m.summary}</p></details> : null}
      <span className="panel-muted">{m.tokens.toLocaleString()} tokens · ${m.cost_usd}</span>
      {milestoneNeedsAction(m) ? (
        <div className="panel-row">
          {m.status === 'awaiting_approval' ? (
            <>
              <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => onAction('approve')}>Approve milestone</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => onAction('reject')}>Reject</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => onAction('skip')}>Skip</button>
            </>
          ) : (
            <>
              <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => onAction('retry')}>Retry milestone</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => onAction('skip')}>Skip milestone</button>
            </>
          )}
        </div>
      ) : null}
    </li>
  );
}

export function ProjectDetail({ project, reload, setError }: {
  project: AutonomousProjectDetail; reload: () => Promise<void>; setError: (m: string | null) => void;
}): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const { busy, act } = useAction((m) => setError(m));
  const [tokens, setTokens] = useState(String(project.budget?.max_tokens ?? ''));
  const run = (fn: () => Promise<unknown>) => { setError(null); void act(fn).then(reload); };
  const live = ['active', 'paused', 'blocked'].includes(project.status);
  return (
    <div className="panel-stack">
      <div className="panel-row">
        <strong>{project.title}</strong><Badge value={project.status} />
        <span className="panel-muted">{project.total_tokens.toLocaleString()} tokens · ${project.cost_usd} · updated {formatDate(project.updated_at)}</span>
      </div>
      <p>{project.objective}</p>
      <progress value={Math.round(project.progress * 100)} max={100} aria-label="Project progress" />
      <span className="panel-muted" role="status">{Math.round(project.progress * 100)}% of milestones done</span>
      {project.error ? <div className="state-error" role="alert">{project.error}</div> : null}
      {live ? (
        <div className="panel-row">
          {project.status === 'active' ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => run(() => projectAction(r, project.id, 'pause'))}>Pause project</button> : null}
          {project.status === 'paused' ? <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => run(() => projectAction(r, project.id, 'resume'))}>Resume project</button> : null}
          <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => { if (window.confirm('Cancel this project and its running milestones?')) run(() => projectAction(r, project.id, 'cancel')); }}>Cancel project</button>
        </div>
      ) : null}
      {project.status === 'paused' ? (
        <div className="panel-row">
          <label className="field-label" htmlFor={`budget-${project.id}`}>Token budget</label>
          <input id={`budget-${project.id}`} className="field-control" type="number" min={1000} value={tokens} onChange={(e) => setTokens(e.target.value)} />
          <button type="button" className="button-secondary panel-button-sm" disabled={busy || !tokens} onClick={() => run(() => updateProjectBudget(r, project.id, { ...project.budget, max_tokens: Number(tokens) }))}>Update budget</button>
        </div>
      ) : null}
      <ol className="panel-stack" aria-label="Milestones">
        {project.milestones.map((m) => (
          <MilestoneRow key={m.id} m={m} busy={busy} onAction={(a) => run(() => milestoneAction(r, project.id, m.id, a))} />
        ))}
      </ol>
      <details>
        <summary>Checkpoints ({project.checkpoints.length})</summary>
        <ul className="panel-stack">
          {project.checkpoints.map((c, i) => (
            <li key={i} className="panel-muted">{formatDate(c.at)} · {c.kind}{c.milestone ? ` · ${c.milestone}` : ''}{c.note ? ` — ${c.note}` : ''}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}

export function AutonomousProjectsSection(): ReactElement {
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const list = useLoader((req) => listAutonomousProjects(req), [], 5000);
  const detail = useLoader(
    async (req) => (selected === null ? null : getAutonomousProject(req, selected)), [selected], 3000,
  );
  const reloadAll = async () => { await Promise.all([list.reload(), detail.reload()]); };
  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? list.error} />
      <NewProjectForm onCreated={(id) => { setSelected(id); void list.reload(); }} />
      <Card title="Your autonomous projects">
        {list.loading && !list.data ? <Loading /> : null}
        {list.data && list.data.length === 0 ? <Empty>No autonomous projects yet. Describe an objective and its milestones above.</Empty> : null}
        <ul className="panel-stack">
          {list.data?.map((p) => (
            <li key={p.id}>
              <button type="button" className={selected === p.id ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} aria-pressed={selected === p.id} onClick={() => setSelected(p.id)}>
                {p.title}
              </button>{' '}
              <Badge value={p.status} /> <span className="panel-muted">{Math.round(p.progress * 100)}%</span>
            </li>
          ))}
        </ul>
      </Card>
      {detail.data ? <Card><ProjectDetail project={detail.data} reload={reloadAll} setError={setError} /></Card> : null}
    </div>
  );
}
