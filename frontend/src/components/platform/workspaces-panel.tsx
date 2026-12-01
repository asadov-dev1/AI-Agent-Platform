'use client';

import { ProjectKnowledge } from '@/components/platform/project-knowledge';
import Link from 'next/link';
import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage, formatDate } from '@/components/ui/panel';
import {
  addProjectMember, addWorkspaceMember, createProject, createWorkspace, deleteProject, deleteWorkspace,
  listProjectMembers, listProjects, listWorkspaceMembers, listWorkspaces, removeProjectMember,
  removeWorkspaceMember, updateProject, updateWorkspace,
} from '@/lib/api/workspaces';
import { useAction, useLoader } from '@/lib/use-loader';
import { useChatCatalogs } from '@/lib/use-chat-catalogs';
import type { ProjectItem, ProjectRole, WorkspaceItem, WorkspaceRole } from '@/types/api';

const canManage = (role: string | undefined) => role === 'owner' || role === 'admin';

/** Inline name/description editor shared by workspaces and projects. */
function EditForm({ name, description, busy, onSave, onCancel }: {
  name: string; description: string | null; busy: boolean;
  onSave: (name: string, description: string | null) => void; onCancel: () => void;
}): ReactElement {
  const [n, setN] = useState(name);
  const [d, setD] = useState(description ?? '');
  return (
    <form className="panel-stack" onSubmit={(e: FormEvent) => { e.preventDefault(); onSave(n.trim(), d.trim() || null); }}>
      <label className="field-label">Name
        <input className="field-control" value={n} maxLength={255} required onChange={(e) => setN(e.target.value)} />
      </label>
      <label className="field-label">Description
        <textarea className="field-control" value={d} maxLength={2000} rows={2} onChange={(e) => setD(e.target.value)} />
      </label>
      <div className="panel-row">
        <button type="submit" className="button-primary panel-button-sm" disabled={busy || !n.trim()}>Save</button>
        <button type="button" className="button-quiet panel-button-sm" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function MembersCard<R extends string>({ title, scopeKey, roles, load, add, remove, manage }: {
  title: string; scopeKey: string; roles: readonly R[];
  load: () => Promise<Array<{ user_id: number; username: string; role: R; created_at: string }>>;
  add: (userId: number, role: R) => Promise<unknown>;
  remove: (userId: number) => Promise<unknown>;
  manage: boolean;
}): ReactElement {
  const [error, setError] = useState<string | null>(null);
  const [userId, setUserId] = useState('');
  const [role, setRole] = useState<R>(roles[roles.length - 1]);
  const { busy, act } = useAction(setError);
  const members = useLoader(() => load(), [scopeKey]);
  return (
    <Card title={title}>
      <ErrorNote message={error ?? members.error} />
      {members.loading && !members.data ? <Loading /> : null}
      {members.data && members.data.length === 0 ? <Empty>No members.</Empty> : null}
      <ul className="panel-list">
        {(members.data ?? []).map((m) => (
          <li key={m.user_id} className="panel-row">
            <span>{m.username} <span className="panel-muted">#{m.user_id}</span></span>
            <Badge value={m.role} />
            {manage && m.role !== 'owner' ? (
              <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                aria-label={`Remove ${m.username}`}
                onClick={() => { if (window.confirm(`Remove ${m.username}?`)) void act(async () => { await remove(m.user_id); await members.reload(); }); }}>
                Remove
              </button>
            ) : null}
          </li>
        ))}
      </ul>
      {manage ? (
        <form className="panel-row" onSubmit={(e: FormEvent) => {
          e.preventDefault();
          const id = Number(userId);
          if (!Number.isInteger(id) || id <= 0) { setError('Enter a valid numeric user ID.'); return; }
          void act(async () => { await add(id, role); setUserId(''); await members.reload(); });
        }}>
          <input className="field-control" inputMode="numeric" aria-label="User ID" placeholder="User ID"
            value={userId} onChange={(e) => setUserId(e.target.value.replace(/\D/g, ''))} />
          <select className="field-control" aria-label="Role" value={role} onChange={(e) => setRole(e.target.value as R)}>
            {roles.filter((r) => r !== 'owner').map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
          <button type="submit" className="button-secondary panel-button-sm" disabled={busy || !userId}>Add member</button>
        </form>
      ) : null}
    </Card>
  );
}

const WS_ROLES: readonly WorkspaceRole[] = ['owner', 'admin', 'member'];
function AgentSetupForm({ project, busy, onSave, onCancel }: {
  project: ProjectItem; busy: boolean;
  onSave: (v: { instructions: string | null; default_agent_id: string | null; default_model: string | null }) => void;
  onCancel: () => void;
}): ReactElement {
  const { models, agents, isLoading } = useChatCatalogs();
  const [instructions, setInstructions] = useState(project.instructions ?? '');
  const [agentId, setAgentId] = useState(project.default_agent_id ?? '');
  const [model, setModel] = useState(project.default_model ?? '');
  const id = `p${project.id}-setup`;
  return (
    <form className="panel-form" onSubmit={(e: FormEvent) => {
      e.preventDefault();
      onSave({ instructions: instructions.trim() || null, default_agent_id: agentId || null, default_model: model || null });
    }}>
      <label className="field-label" htmlFor={`${id}-instructions`}>Project instructions</label>
      <textarea id={`${id}-instructions`} className="text-input" rows={6} maxLength={8000} value={instructions}
        placeholder="Context every agent should know in this project: goals, conventions, audience, tone…"
        onChange={(e) => setInstructions(e.target.value)} />
      <p className="panel-muted">{instructions.length}/8000. Given to agents as reference context in every chat of this project.</p>
      <label className="field-label" htmlFor={`${id}-agent`}>Default agent</label>
      <select id={`${id}-agent`} className="text-input" value={agentId} disabled={isLoading} onChange={(e) => setAgentId(e.target.value)}>
        <option value="">Automatic selection</option>
        {agentId && !agents.some((a) => a.agent_id === agentId) ? <option value={agentId}>{agentId} (unavailable)</option> : null}
        {agents.map((a) => <option key={a.agent_id} value={a.agent_id}>{a.display_name}</option>)}
      </select>
      <label className="field-label" htmlFor={`${id}-model`}>Default model</label>
      <select id={`${id}-model`} className="text-input" value={model} disabled={isLoading} onChange={(e) => setModel(e.target.value)}>
        <option value="">Automatic routing</option>
        {model && !models.some((m) => m.model_id === model) ? <option value={model}>{model} (unavailable)</option> : null}
        {models.map((m) => <option key={m.model_id} value={m.model_id}>{m.display_name}</option>)}
      </select>
      <div className="panel-row">
        <button type="submit" className="button-primary panel-button-sm" disabled={busy}>Save setup</button>
        <button type="button" className="button-quiet panel-button-sm" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

const PROJECT_ROLES: readonly ProjectRole[] = ['owner', 'admin', 'member', 'viewer'];

function ProjectRow({ project, selected, onSelect, onChanged, onDeleted }: {
  project: ProjectItem; selected: boolean; onSelect: () => void; onChanged: () => Promise<void>; onDeleted: () => Promise<void>;
}): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [showMembers, setShowMembers] = useState(false);
  const [showKnowledge, setShowKnowledge] = useState(false);
  const [settingUp, setSettingUp] = useState(false);
  const { busy, act } = useAction(setError);
  const manage = canManage(project.member_role);
  return (
    <li className={`panel-card ${selected ? 'panel-card-selected' : ''}`}>
      <ErrorNote message={error} />
      {editing ? (
        <EditForm name={project.name} description={project.description} busy={busy} onCancel={() => setEditing(false)}
          onSave={(name, description) => void act(async () => {
            await updateProject(requestAuthenticated, project.id, { name, description }); setEditing(false); await onChanged();
          })} />
      ) : settingUp ? (
        <AgentSetupForm project={project} busy={busy} onCancel={() => setSettingUp(false)}
          onSave={(config) => void act(async () => {
            await updateProject(requestAuthenticated, project.id, config); setSettingUp(false); await onChanged();
          })} />
      ) : (
        <>
          <div className="panel-row">
            <strong>{project.name}</strong> <Badge value={project.member_role ?? 'member'} />
            {selected ? <Badge value="active" /> : null}
          </div>
          {project.description ? <p>{project.description}</p> : null}
          <p className="panel-muted">
            Agent: {project.default_agent_id ?? 'automatic'} · Model: {project.default_model ?? 'automatic'} · {project.instructions ? 'Has project instructions' : 'No project instructions'}
          </p>
          <p className="panel-muted">Updated {formatDate(project.updated_at)}</p>
          <div className="panel-row">
            <button type="button" className="button-secondary panel-button-sm" disabled={selected} onClick={onSelect}>
              {selected ? 'Active project' : 'Make active'}
            </button>
            <button type="button" className="button-quiet panel-button-sm" aria-expanded={showMembers} onClick={() => setShowMembers((v) => !v)}>
              Members
            </button>
            <button type="button" className="button-quiet panel-button-sm" aria-expanded={showKnowledge} onClick={() => setShowKnowledge((v) => !v)}>
              Knowledge
            </button>
            <Link href={`/chat`} className="button-quiet panel-button-sm" onClick={onSelect}>Open chats</Link>
            {manage ? <button type="button" className="button-quiet panel-button-sm" onClick={() => setEditing(true)}>Edit</button> : null}
            {manage ? <button type="button" className="button-quiet panel-button-sm" onClick={() => setSettingUp(true)}>Agent setup</button> : null}
            {project.member_role === 'owner' ? (
              <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                onClick={() => { if (window.confirm(`Delete project "${project.name}"? This cannot be undone.`)) void act(async () => { await deleteProject(requestAuthenticated, project.id); await onDeleted(); }); }}>
                Delete
              </button>
            ) : null}
          </div>
        </>
      )}
      {showKnowledge ? <ProjectKnowledge projectId={project.id} /> : null}
      {showMembers ? (
        <MembersCard title="Project members" scopeKey={`p${project.id}`} roles={PROJECT_ROLES} manage={manage}
          load={() => listProjectMembers(requestAuthenticated, project.id)}
          add={(user_id, role) => addProjectMember(requestAuthenticated, project.id, { user_id, role })}
          remove={(uid) => removeProjectMember(requestAuthenticated, project.id, uid)} />
      ) : null}
    </li>
  );
}

function WorkspaceDetail({ workspace, onChanged, onDeleted }: {
  workspace: WorkspaceItem; onChanged: () => Promise<void>; onDeleted: () => Promise<void>;
}): ReactElement {
  const { requestAuthenticated } = useAuth();
  const { selectedProjectId, setSelectedProjectId } = useWorkspaceProject();
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [newProject, setNewProject] = useState('');
  const { busy, act } = useAction(setError);
  const projects = useLoader((r) => listProjects(r, { workspaceId: workspace.id, limit: 100 }), [workspace.id]);
  const manage = canManage(workspace.member_role);

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? projects.error} />
      <Card title={workspace.name} actions={manage && !editing ? (
        <div className="panel-row">
          <button type="button" className="button-quiet panel-button-sm" onClick={() => setEditing(true)}>Edit</button>
          {workspace.member_role === 'owner' ? (
            <button type="button" className="button-quiet panel-button-sm" disabled={busy}
              onClick={() => { if (window.confirm(`Delete workspace "${workspace.name}" and all its projects? This cannot be undone.`)) void act(async () => { await deleteWorkspace(requestAuthenticated, workspace.id); await onDeleted(); }); }}>
              Delete
            </button>
          ) : null}
        </div>
      ) : null}>
        {editing ? (
          <EditForm name={workspace.name} description={workspace.description} busy={busy} onCancel={() => setEditing(false)}
            onSave={(name, description) => void act(async () => {
              await updateWorkspace(requestAuthenticated, workspace.id, { name, description }); setEditing(false); await onChanged();
            })} />
        ) : (
          <>
            {workspace.description ? <p>{workspace.description}</p> : <p className="panel-muted">No description.</p>}
            <p className="panel-muted">Your role: <Badge value={workspace.member_role ?? 'member'} /> · created {formatDate(workspace.created_at)}</p>
          </>
        )}
      </Card>

      <Card title="Projects">
        <form className="panel-row" onSubmit={(e: FormEvent) => {
          e.preventDefault();
          void act(async () => {
            const p = await createProject(requestAuthenticated, { name: newProject.trim(), description: null }, workspace.id);
            setNewProject(''); setSelectedProjectId(p.id); await projects.reload();
          });
        }}>
          <input className="field-control" aria-label="New project name" placeholder="New project name" maxLength={255}
            value={newProject} onChange={(e) => setNewProject(e.target.value)} />
          <button type="submit" className="button-primary panel-button-sm" disabled={busy || !newProject.trim()}>Create project</button>
        </form>
        {projects.loading && !projects.data ? <Loading /> : null}
        {projects.data && projects.data.length === 0 ? <Empty>No projects yet. Projects scope files, chats and runs.</Empty> : null}
        <ul className="panel-list">
          {(projects.data ?? []).map((p) => (
            <ProjectRow key={p.id} project={p} selected={selectedProjectId === p.id}
              onSelect={() => setSelectedProjectId(p.id)}
              onChanged={projects.reload}
              onDeleted={async () => { if (selectedProjectId === p.id) setSelectedProjectId(null); await projects.reload(); }} />
          ))}
        </ul>
      </Card>

      <MembersCard title="Workspace members" scopeKey={`w${workspace.id}`} roles={WS_ROLES} manage={manage}
        load={() => listWorkspaceMembers(requestAuthenticated, workspace.id)}
        add={(user_id, role) => addWorkspaceMember(requestAuthenticated, workspace.id, { user_id, role })}
        remove={(uid) => removeWorkspaceMember(requestAuthenticated, workspace.id, uid)} />
    </div>
  );
}

export function WorkspacesPanel(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const { selectedWorkspaceId, setSelectedWorkspaceId, setSelectedProjectId } = useWorkspaceProject();
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const { busy, act } = useAction(setError);
  const workspaces = useLoader((r) => listWorkspaces(r, { limit: 100 }));
  const selected = workspaces.data?.find((w) => w.id === selectedWorkspaceId) ?? workspaces.data?.[0] ?? null;

  const select = (id: number) => { setSelectedWorkspaceId(id); setSelectedProjectId(null); };

  return (
    <PanelPage title="Workspaces & projects"
      description="Workspaces group people; projects inside them scope files, conversations and runs. The active selection applies across the app.">
      <ErrorNote message={error ?? workspaces.error} />
      <div className="panel-split">
        <Card title="Your workspaces">
          <form className="panel-row" onSubmit={(e: FormEvent) => {
            e.preventDefault();
            void act(async () => {
              const w = await createWorkspace(requestAuthenticated, { name: name.trim(), description: null });
              setName(''); await workspaces.reload(); select(w.id);
            });
          }}>
            <input className="field-control" aria-label="New workspace name" placeholder="New workspace name" maxLength={255}
              value={name} onChange={(e) => setName(e.target.value)} />
            <button type="submit" className="button-primary panel-button-sm" disabled={busy || !name.trim()}>Create</button>
          </form>
          {workspaces.loading && !workspaces.data ? <Loading /> : null}
          {workspaces.data && workspaces.data.length === 0 ? <Empty>No workspaces yet. Create one to get started.</Empty> : null}
          <ul className="panel-list" aria-label="Workspaces">
            {(workspaces.data ?? []).map((w) => (
              <li key={w.id}>
                <button type="button" className={`workspace-item ${selected?.id === w.id ? 'workspace-item-active' : ''}`}
                  aria-current={selected?.id === w.id ? 'true' : undefined} onClick={() => select(w.id)}>
                  <span className="workspace-item-main">
                    <span className="workspace-item-name">{w.name}</span>
                    <span className="workspace-item-role">{w.member_role ?? 'member'}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        {selected ? (
          <WorkspaceDetail key={selected.id} workspace={selected} onChanged={workspaces.reload}
            onDeleted={async () => { setSelectedWorkspaceId(null); setSelectedProjectId(null); await workspaces.reload(); }} />
        ) : null}
      </div>
    </PanelPage>
  );
}
