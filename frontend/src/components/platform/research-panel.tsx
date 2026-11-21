'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { getAgents, getModels } from '@/lib/api/catalog';
import { getWorkflowRun, listApprovals } from '@/lib/api/platform';
import {
  deleteResearch, getResearch, listResearch, listResearchSources, renameResearch, searchClaims, searchSources,
  startResearch, updateResearch,
} from '@/lib/api/research';
import { listProjects } from '@/lib/api/workspaces';
import { STATUS_LABEL, describeStatus, isResearchLive, safeHref } from '@/lib/research';
import { useGoalRunActions } from '@/lib/use-goal-run-actions';
import { useAction, useLoader } from '@/lib/use-loader';
import type { ClaimStatus, ResearchClaimItem, ResearchDepth, ResearchSource, ResearchSummary, RunBudget } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage, formatDate, tabListKeys } from '@/components/ui/panel';
import { GoalRunView } from '@/components/platform/goal-run-view';
import { EvidenceViewer, SourceViewer } from '@/components/platform/research-evidence';
import { ExportControls, ReportView } from '@/components/platform/research-report';

type Tab = 'progress' | 'report' | 'evidence';

const DEPTHS: { value: ResearchDepth; label: string }[] = [
  { value: 'quick', label: 'Quick — 2–3 subquestions' },
  { value: 'standard', label: 'Standard — 3–5 subquestions' },
  { value: 'deep', label: 'Deep — 5 or more subquestions' },
];

function NewResearchForm({ onStarted }: { onStarted: (id: number) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [question, setQuestion] = useState('');
  const [depth, setDepth] = useState<ResearchDepth>('standard');
  const [projectId, setProjectId] = useState('');
  const [reviewPlan, setReviewPlan] = useState(true);
  const [maxCost, setMaxCost] = useState('');
  const [criticModel, setCriticModel] = useState('');
  const { busy, act } = useAction(setError);
  const projects = useLoader((req) => listProjects(req, { limit: 100 }));
  const models = useLoader((req) => getModels(req));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    const budget: Partial<RunBudget> = {};
    if (maxCost.trim()) budget.max_cost_usd = Number(maxCost);
    let startedId: number | null = null;
    const ok = await act(async () => {
      const created = await startResearch(r, question.trim(), {
        depth,
        project_id: projectId ? Number(projectId) : null,
        budget,
        require_plan_approval: reviewPlan,
        critic_model: criticModel || null,
      });
      startedId = created.id;
    });
    if (ok && startedId !== null) {
      setQuestion('');
      onStarted(startedId);
    }
  };

  return (
    <Card title="New research">
      <form className="panel-stack" onSubmit={(e) => void submit(e)}>
        <ErrorNote message={error ?? projects.error} />
        <label className="field-label" htmlFor="research-question">Research question</label>
        <textarea id="research-question" className="field-control panel-textarea" required minLength={8} maxLength={2000} value={question} onChange={(e) => setQuestion(e.target.value)} />
        <label className="field-label" htmlFor="research-depth">Depth</label>
        <select id="research-depth" className="field-control" value={depth} onChange={(e) => setDepth(e.target.value as ResearchDepth)}>
          {DEPTHS.map((d) => <option key={d.value} value={d.value}>{d.label}</option>)}
        </select>
        <label className="field-label" htmlFor="research-project">Project (shares its memory with the research)</label>
        <select id="research-project" className="field-control" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
          <option value="">No project</option>
          {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <label className="panel-row">
          <input type="checkbox" checked={reviewPlan} onChange={(e) => setReviewPlan(e.target.checked)} />
          Let me review and edit the research plan before it runs
        </label>
        <label className="field-label" htmlFor="research-critic">Critic model (optional — a different model gives an independent evidence check)</label>
        <select id="research-critic" className="field-control" value={criticModel} onChange={(e) => setCriticModel(e.target.value)}>
          <option value="">Platform default</option>
          {models.data?.map((m) => <option key={m.model_id} value={m.model_id}>{m.display_name}</option>)}
        </select>
        <label className="field-label" htmlFor="research-cost">Cost limit in USD (optional)</label>
        <input id="research-cost" className="field-control" type="number" min={0.01} step={0.01} value={maxCost} onChange={(e) => setMaxCost(e.target.value)} />
        <button type="submit" className="button-primary panel-button-sm" disabled={busy || question.trim().length < 8}>Start research</button>
      </form>
    </Card>
  );
}

function LiveSources({ researchId, live }: { researchId: number; live: boolean }): ReactElement {
  const sources = useLoader((r) => listResearchSources(r, researchId), [researchId], live ? 3000 : undefined);
  const [open, setOpen] = useState<number | null>(null);
  const items = sources.data ?? [];
  return (
    <div className="panel-stack">
      <strong>Sources collected ({items.length})</strong>
      {sources.loading && !sources.data ? <Loading /> : null}
      {items.length === 0 && !sources.loading ? <span className="panel-muted">{live ? 'Waiting for the agents to find sources…' : 'No sources were collected.'}</span> : null}
      <ul className="panel-stack" aria-label="Collected sources">
        {items.map((s) => (
          <li key={s.id} className="panel-row">
            <button type="button" className="button-quiet panel-button-sm" onClick={() => setOpen(s.id)}>{s.title || s.domain}</button>
            <span className="panel-muted">
              {s.domain} · {s.published_at ? formatDate(s.published_at) : 'date unknown'}{s.fetched ? ' · read' : ' · snippet'}
              {s.carried_from_id ? ' · carried over' : ''}
            </span>
          </li>
        ))}
      </ul>
      {open !== null ? <SourceViewer sourceId={open} onClose={() => setOpen(null)} /> : null}
    </div>
  );
}

function ResearchDetailView({ id, onChanged, onOpen }: { id: number; onChanged: () => void; onOpen: (id: number | null) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab | null>(null);
  const [title, setTitle] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const detail = useLoader((req) => getResearch(req, id), [id], 3000);
  const data = detail.data;
  const runId = data?.run_id ?? null;
  const run = useLoader(
    async (req) => (runId ? getWorkflowRun(req, runId) : null),
    [runId],
    data && (isResearchLive(data) || data.report_status === 'pending') ? 2500 : undefined,
  );
  const pending = useLoader((req) => listApprovals(req, 'pending'), [id], 5000);
  const agents = useLoader((req) => getAgents(req));
  const reload = async () => { await Promise.all([detail.reload(), run.reload(), pending.reload()]); onChanged(); };
  const actionsFor = useGoalRunActions(act, busy, reload);

  if (detail.loading && !data) return <Loading />;
  if (!data) return <ErrorNote message={detail.error ?? 'Research not found.'} />;
  const ready = data.report_status === 'ready' && data.report !== null && data.document !== null;
  const active: Tab = tab ?? (ready ? 'report' : 'progress');
  const pendingIds = pending.data ? new Set(pending.data.map((a) => a.id)) : null;
  const live = isResearchLive(data);

  const tabButton = (value: Tab, label: string, disabled = false) => (
    <button key={value} type="button" role="tab" aria-selected={active === value} disabled={disabled} className={active === value ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} onClick={() => setTab(value)}>{label}</button>
  );

  return (
    <Card title={data.title} actions={<button type="button" className="button-quiet panel-button-sm" onClick={() => onOpen(null)}>Close</button>}>
      <ErrorNote message={error ?? detail.error} />
      <div className="panel-row">
        <Badge value={data.status === 'completed' && !ready ? data.report_status : data.status} />
        <span className="panel-muted">
          {describeStatus(data)} · {data.source_count} sources · {data.total_tokens.toLocaleString()} tokens · ${data.cost_usd} · {formatDate(data.created_at)}
          {data.parent_id ? ` · update of research #${data.parent_id}` : ''}
        </span>
      </div>
      <div>{data.question}</div>
      {data.subquestions.length > 0 ? (
        <details>
          <summary>Subquestions ({data.subquestions.length})</summary>
          <ol>{data.subquestions.map((q) => <li key={q.id}>{q.question}<span className="panel-muted"> — {q.focus}</span></li>)}</ol>
        </details>
      ) : null}
      {data.report_error ? <div className="state-error" role="alert">{data.report_error}</div> : null}

      <div role="tablist" onKeyDown={tabListKeys} aria-label="Research views" className="panel-row">
        {tabButton('progress', live ? 'Progress (live)' : 'Progress')}
        {tabButton('report', 'Report', !ready)}
        {tabButton('evidence', 'Evidence', !ready)}
      </div>

      {active === 'progress' ? (
        <div className="panel-stack" role="tabpanel" aria-label="Progress">
          {run.data ? (
            <GoalRunView
              run={run.data}
              agents={agents.data ?? []}
              actions={actionsFor(run.data)}
              approvalExpired={run.data.status === 'planned' && pendingIds != null && run.data.config?.plan_approval_id != null ? !pendingIds.has(run.data.config.plan_approval_id) : false}
            />
          ) : <Loading />}
          <LiveSources researchId={data.id} live={live} />
        </div>
      ) : null}

      {active === 'report' && ready && data.document && data.report ? (
        <div className="panel-stack" role="tabpanel" aria-label="Report">
          <div className="panel-muted">
            {Object.entries(data.report.stats.claims_by_status).map(([status, count]) => `${count} ${STATUS_LABEL[status as ClaimStatus] ?? status}`).join(' · ')}
          </div>
          <ExportControls researchId={data.id} title={data.title} />
          <ReportView researchId={data.id} blocks={data.document} />
        </div>
      ) : null}

      {active === 'evidence' && ready && data.report ? (
        <div role="tabpanel" aria-label="Evidence"><EvidenceViewer report={data.report} /></div>
      ) : null}

      <div className="panel-row" role="group" aria-label="Research actions">
        {ready ? (
          <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void act(async () => {
            const created = await updateResearch(r, data.id, { require_plan_approval: true });
            onOpen(created.id);
          }).then(onChanged)}>Update this research</button>
        ) : null}
        <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => {
          const next = window.prompt('Rename research', title ?? data.title);
          if (next && next.trim()) { setTitle(next.trim()); void act(() => renameResearch(r, data.id, next.trim())).then(reload); }
        }}>Rename</button>
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || live} title={live ? 'Cancel the run before deleting' : undefined} onClick={() => {
          if (window.confirm('Delete this research, its sources and claims?')) void act(() => deleteResearch(r, data.id)).then(() => { onOpen(null); onChanged(); });
        }}>Delete</button>
      </div>
    </Card>
  );
}

function SourceLibrary({ onOpen }: { onOpen: (researchId: number) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState<ClaimStatus | ''>('');
  const [results, setResults] = useState<{ sources: ResearchSource[]; claims: ResearchClaimItem[] } | null>(null);
  const [viewing, setViewing] = useState<number | null>(null);
  const { busy, act } = useAction(setError);

  const search = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    await act(async () => {
      const [sources, claims] = await Promise.all([
        searchSources(r, { q: q.trim() || undefined }),
        searchClaims(r, { q: q.trim() || undefined, status: status || undefined }),
      ]);
      setResults({ sources, claims });
    });
  };

  return (
    <Card title="Source library and evidence search">
      <form className="panel-row" role="search" onSubmit={(e) => void search(e)}>
        <label className="field-label" htmlFor="library-q">Search sources and claims</label>
        <input id="library-q" className="field-control" type="search" minLength={2} maxLength={200} value={q} onChange={(e) => setQ(e.target.value)} />
        <label className="field-label" htmlFor="library-status">Claim status</label>
        <select id="library-status" className="field-control" value={status} onChange={(e) => setStatus(e.target.value as ClaimStatus | '')}>
          <option value="">Any</option>
          {(Object.keys(STATUS_LABEL) as ClaimStatus[]).map((s) => <option key={s} value={s}>{s.replace('_', ' ')}</option>)}
        </select>
        <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Search</button>
      </form>
      <ErrorNote message={error} />
      {results ? (
        <div className="panel-stack">
          <strong>Sources ({results.sources.length})</strong>
          {results.sources.length === 0 ? <Empty>No matching sources.</Empty> : null}
          <ul className="panel-stack" aria-label="Matching sources">
            {results.sources.map((s) => (
              <li key={s.id} className="panel-row">
                <button type="button" className="button-quiet panel-button-sm" onClick={() => setViewing(s.id)}>{s.title || s.domain}</button>
                <span className="panel-muted">{s.domain} · {s.published_at ? formatDate(s.published_at) : 'date unknown'} ·</span>
                <button type="button" className="button-quiet panel-button-sm" onClick={() => onOpen(s.research_id)}>research #{s.research_id}</button>
                {safeHref(s.url) ? <a href={safeHref(s.url) ?? undefined} target="_blank" rel="noopener noreferrer nofollow">open</a> : null}
              </li>
            ))}
          </ul>
          <strong>Claims ({results.claims.length})</strong>
          {results.claims.length === 0 ? <Empty>No matching claims.</Empty> : null}
          <ul className="panel-stack" aria-label="Matching claims">
            {results.claims.map((c) => (
              <li key={c.id} className="panel-row">
                <Badge value={c.status} /><span>{c.claim_text}</span>
                <button type="button" className="button-quiet panel-button-sm" onClick={() => onOpen(c.research_id)}>research #{c.research_id}</button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {viewing !== null ? <SourceViewer sourceId={viewing} onClose={() => setViewing(null)} /> : null}
    </Card>
  );
}

export function ResearchPanel(): ReactElement {
  const [filter, setFilter] = useState('');
  const [selected, setSelected] = useState<number | null>(null);
  const history = useLoader((req) => listResearch(req, filter.trim().length >= 2 ? filter.trim() : undefined), [filter], 4000);
  const items: ResearchSummary[] = history.data ?? [];

  return (
    <PanelPage title="Research Lab" description="Ask a research question. The platform plans subquestions, lets you review and edit the plan, sends source-hunting agents to search and read the web, cross-checks claims against independent sources, has a critic challenge weak evidence, and writes a cited report that separates facts, estimates and unresolved questions. Every citation is checked against the retrieved source text.">
      <ErrorNote message={history.error} />
      <NewResearchForm onStarted={(id) => { setSelected(id); void history.reload(); }} />
      {selected !== null ? <ResearchDetailView key={selected} id={selected} onChanged={() => void history.reload()} onOpen={setSelected} /> : null}
      <Card title="Research history">
        <label className="field-label" htmlFor="research-filter">Filter by title or question</label>
        <input id="research-filter" className="field-control" type="search" maxLength={200} value={filter} onChange={(e) => setFilter(e.target.value)} />
        {history.loading && !history.data ? <Loading /> : null}
        {history.data && items.length === 0 ? <Empty>{filter ? 'No research matches.' : 'No research yet. Ask your first question above.'}</Empty> : null}
        <ul className="panel-stack" aria-label="Research history">
          {items.map((item) => (
            <li key={item.id} className="panel-row">
              <button type="button" className="button-quiet panel-button-sm" aria-current={selected === item.id} onClick={() => setSelected(item.id)}>{item.title}</button>
              <Badge value={item.status === 'completed' && item.report_status !== 'ready' ? item.report_status : item.status} />
              <span className="panel-muted">{item.source_count} sources · {formatDate(item.created_at)}{item.parent_id ? ` · update of #${item.parent_id}` : ''}</span>
            </li>
          ))}
        </ul>
      </Card>
      <SourceLibrary onOpen={setSelected} />
    </PanelPage>
  );
}
