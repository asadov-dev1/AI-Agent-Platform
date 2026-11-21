'use client';

import { useCallback, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { CodeIntel, FileBrowser } from '@/components/platform/code-browser';
import { NewTaskForm, TaskList, TaskView } from '@/components/platform/code-task';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage, formatDate, tabListKeys } from '@/components/ui/panel';
import {
  connectAccount, createCodeProject, deleteCodeProject, deleteConnection, fileDependencies, findSymbols, listCodeProjects,
  listConnections, listRepositories, projectFile, projectTree, reindexProject, searchCode, syncProject, traceSymbol,
} from '@/lib/api/code';
import { listProjects } from '@/lib/api/workspaces';
import { projectBusy } from '@/lib/code';
import { useAction, useLoader } from '@/lib/use-loader';
import type { CodeProject, RepositoryInfo } from '@/types/code';

function Connections({ onChanged }: { onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [host, setHost] = useState('github.com');
  const [token, setToken] = useState('');
  const { busy, act } = useAction(setError);
  const connections = useLoader((req) => listConnections(req));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => connectAccount(r, host.trim(), token.trim()))) { setToken(''); await connections.reload(); onChanged(); }
  };

  return (
    <Card title="Git accounts">
      <ErrorNote message={error ?? connections.error} />
      <div className="panel-muted">A personal access token lets the platform clone private repositories and — only after your approval — push a branch and open a draft pull request. Tokens are stored encrypted and never shown again; use the narrowest scope that works (repository contents + pull requests).</div>
      <ul className="panel-stack" aria-label="Connected accounts">
        {(connections.data ?? []).map((c) => (
          <li key={c.id} className="panel-row">
            <strong>{c.account_login}</strong><span className="panel-muted">{c.provider} · {c.host} · token {c.token_hint} · added {formatDate(c.created_at)}</span>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => {
              if (window.confirm(`Remove ${c.account_login}@${c.host}? Also revoke the token at the provider.`)) void act(() => deleteConnection(r, c.id)).then(() => { void connections.reload(); onChanged(); });
            }}>Remove</button>
          </li>
        ))}
      </ul>
      {connections.data && connections.data.length === 0 ? <Empty>No accounts connected. Public repositories can still be cloned without one.</Empty> : null}
      <form className="panel-row" onSubmit={(e) => void submit(e)}>
        <label className="field-label" htmlFor="git-host">Git host</label>
        <input id="git-host" className="field-control" required maxLength={255} value={host} onChange={(e) => setHost(e.target.value)} />
        <label className="field-label" htmlFor="git-token">Access token</label>
        <input id="git-token" className="field-control" type="password" autoComplete="off" required minLength={8} maxLength={500} value={token} onChange={(e) => setToken(e.target.value)} />
        <button type="submit" className="button-primary panel-button-sm" disabled={busy || token.trim().length < 8}>Connect account</button>
      </form>
    </Card>
  );
}

function ConnectRepository({ onCreated }: { onCreated: (id: number) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [projectId, setProjectId] = useState('');
  const [url, setUrl] = useState('');
  const [connectionId, setConnectionId] = useState('');
  const [repos, setRepos] = useState<RepositoryInfo[] | null>(null);
  const { busy, act } = useAction(setError);
  const projects = useLoader((req) => listProjects(req, { limit: 100 }));
  const connections = useLoader((req) => listConnections(req));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    let createdId: number | null = null;
    const ok = await act(async () => {
      const created = await createCodeProject(r, { project_id: Number(projectId), repo_url: url.trim(), connection_id: connectionId ? Number(connectionId) : null });
      createdId = created.id;
    });
    if (ok && createdId !== null) { setUrl(''); onCreated(createdId); }
  };

  return (
    <Card title="Connect a repository">
      <form className="panel-stack" onSubmit={(e) => void submit(e)}>
        <ErrorNote message={error ?? projects.error} />
        <label className="field-label" htmlFor="repo-project">Platform project (its files and memory are shared with the repository)</label>
        <select id="repo-project" className="field-control" required value={projectId} onChange={(e) => setProjectId(e.target.value)}>
          <option value="">Choose a project…</option>
          {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <label className="field-label" htmlFor="repo-connection">Account</label>
        <select id="repo-connection" className="field-control" value={connectionId} onChange={(e) => { setConnectionId(e.target.value); setRepos(null); }}>
          <option value="">None — public repository, read-only</option>
          {connections.data?.map((c) => <option key={c.id} value={c.id}>{c.account_login} @ {c.host}</option>)}
        </select>
        {connectionId ? (
          <div className="panel-row">
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(async () => setRepos(await listRepositories(r, Number(connectionId))))}>Browse this account&apos;s repositories</button>
            {repos ? (
              <select aria-label="Repositories of this account" className="field-control" value="" onChange={(e) => { if (e.target.value) setUrl(e.target.value); }}>
                <option value="">{repos.length} repositories — pick one…</option>
                {repos.map((p) => <option key={p.path} value={p.clone_url}>{p.path}{p.private ? ' (private)' : ''}{p.can_push ? '' : ' (read-only)'}</option>)}
              </select>
            ) : null}
          </div>
        ) : null}
        <label className="field-label" htmlFor="repo-url">Repository URL (https only)</label>
        <input id="repo-url" className="field-control" type="url" required minLength={10} maxLength={400} placeholder="https://github.com/owner/repo" value={url} onChange={(e) => setUrl(e.target.value)} />
        <button type="submit" className="button-primary panel-button-sm" disabled={busy || !projectId || url.trim().length < 10}>Clone and index</button>
      </form>
    </Card>
  );
}

function ProjectView({ project, onChanged, onClose }: { project: CodeProject; onChanged: () => void; onClose: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<'tasks' | 'repository' | 'intelligence'>('tasks');
  const [taskId, setTaskId] = useState<number | null>(null);
  const [tasksVersion, setTasksVersion] = useState(0);
  const [openPath, setOpenPath] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const loadDir = useCallback((path: string) => projectTree(r, project.id, path), [r, project.id]);
  const loadFile = useCallback((path: string) => projectFile(r, project.id, path), [r, project.id]);
  const arch = project.architecture;
  const ready = project.status === 'ready';
  const tabBtn = (id: typeof tab, label: string) => (
    <button key={id} type="button" role="tab" aria-selected={tab === id} className={tab === id ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} onClick={() => setTab(id)}>{label}</button>
  );

  return (
    <Card title={project.name} actions={<button type="button" className="button-quiet panel-button-sm" onClick={onClose}>Close</button>}>
      <ErrorNote message={error} />
      <div className="panel-row">
        <Badge value={project.status} />
        <span className="panel-muted">index: </span><Badge value={project.index_status} />
        <span className="panel-muted">{project.host}/{project.repo_path} · {project.default_branch}{project.can_push ? '' : ' · read-only'}</span>
      </div>
      {project.error ? <div className="state-error" role="alert">Clone failed: {project.error}</div> : null}
      {project.index_error ? <div className="state-error" role="alert">Index: {project.index_error}</div> : null}
      {projectBusy(project) ? <div className="panel-muted" role="status">Working… this page updates automatically.</div> : null}
      {arch ? (
        <details>
          <summary>Architecture summary — {arch.files} files, {arch.symbols} symbols{project.embedded_chunks ? ` · ${project.embedded_chunks} chunks embedded` : ' · text search only (no embeddings)'}</summary>
          <ul>
            <li>Languages: {arch.languages.map((l) => `${l.language} (${l.lines} lines)`).join(', ') || '—'}</li>
            <li>Top-level: {arch.top_level.map((t) => `${t.path}/ (${t.files})`).join(', ')}</li>
            {arch.entry_points.length > 0 ? <li>Entry points: {arch.entry_points.join(', ')}</li> : null}
            {arch.central_modules.length > 0 ? <li>Most imported: {arch.central_modules.slice(0, 6).map((m) => `${m.path} (${m.imported_by})`).join(', ')}</li> : null}
            {arch.dependencies.length > 0 ? <li>Dependencies: {arch.dependencies.slice(0, 25).join(', ')}</li> : null}
            <li>Tests: {arch.tests.files} files</li>
          </ul>
        </details>
      ) : null}
      <div className="panel-row" role="group" aria-label="Repository actions">
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !ready || projectBusy(project)} onClick={() => void act(() => syncProject(r, project.id)).then(onChanged)}>Sync with remote</button>
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !ready || projectBusy(project)} onClick={() => void act(() => reindexProject(r, project.id)).then(onChanged)}>Re-index</button>
        <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => {
          if (window.confirm('Remove this repository, its index and workspace from the platform? The remote repository is not touched.')) void act(() => deleteCodeProject(r, project.id)).then(() => { onClose(); onChanged(); });
        }}>Remove</button>
      </div>
      {ready ? (
        <>
          <div role="tablist" onKeyDown={tabListKeys} aria-label="Repository views" className="panel-row">
            {tabBtn('tasks', 'Coding tasks')}{tabBtn('repository', 'Repository')}{tabBtn('intelligence', 'Code intelligence')}
          </div>
          {tab === 'tasks' ? (
            <div className="panel-stack" role="tabpanel" aria-label="Coding tasks">
              <NewTaskForm project={project} onCreated={(id) => { setTaskId(id); setTasksVersion((v) => v + 1); }} />
              <TaskList project={project} selected={taskId} onSelect={setTaskId} reloadKey={tasksVersion} />
              {taskId !== null ? <TaskView key={taskId} taskId={taskId} project={project} onClose={() => setTaskId(null)} onChanged={() => setTasksVersion((v) => v + 1)} /> : null}
            </div>
          ) : null}
          {tab === 'repository' ? (
            <div role="tabpanel" aria-label="Repository">
              <FileBrowser loadDir={loadDir} loadFile={loadFile} openPath={openPath} readOnlyReason="The main checkout is read-only. Start a coding task to change files on a branch." />
            </div>
          ) : null}
          {tab === 'intelligence' ? (
            <div role="tabpanel" aria-label="Code intelligence">
              <CodeIntel
                search={(q) => searchCode(r, project.id, q)} symbols={(n) => findSymbols(r, project.id, n)}
                trace={(n) => traceSymbol(r, project.id, n)} dependencies={(p) => fileDependencies(r, project.id, p)}
                onOpen={(p) => { setOpenPath(p); setTab('repository'); }}
              />
            </div>
          ) : null}
        </>
      ) : null}
    </Card>
  );
}

export function CodeWorkspace(): ReactElement {
  const [selected, setSelected] = useState<number | null>(null);
  const projects = useLoader((req) => listCodeProjects(req), [], 3000);
  const items = projects.data ?? [];
  const current = items.find((p) => p.id === selected) ?? null;

  return (
    <PanelPage title="Coding Workspace" description="Connect a GitHub or GitLab repository, let the platform index and understand it, and give coding agents tasks that run on separate branches in isolated worktrees. Review the diff, run approved commands in the sandbox, get an independent review, then approve and publish a draft pull request — nothing is pushed without your explicit approval.">
      <ErrorNote message={projects.error} />
      <Connections onChanged={() => void projects.reload()} />
      <ConnectRepository onCreated={(id) => { setSelected(id); void projects.reload(); }} />
      {current ? <ProjectView key={current.id} project={current} onChanged={() => void projects.reload()} onClose={() => setSelected(null)} /> : null}
      <Card title="Repositories">
        {projects.loading && !projects.data ? <Loading /> : null}
        {projects.data && items.length === 0 ? <Empty>No repositories yet. Connect one above to start.</Empty> : null}
        <ul className="panel-stack" aria-label="Connected repositories">
          {items.map((p) => (
            <li key={p.id} className="panel-row">
              <button type="button" className="button-quiet panel-button-sm" aria-current={selected === p.id} onClick={() => setSelected(p.id)}>{p.name}</button>
              <Badge value={p.status} />
              <span className="panel-muted">{p.host}/{p.repo_path} · {p.file_count} files · index {p.index_status} · {formatDate(p.created_at)}</span>
            </li>
          ))}
        </ul>
      </Card>
    </PanelPage>
  );
}
