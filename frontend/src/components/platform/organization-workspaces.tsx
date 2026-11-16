'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import {
  can, createOrgProject, createOrgWorkspace, listOrgWorkspaces, setWorkspaceVisibility, type Organization,
} from '@/lib/api/organizations';
import { useAction, useLoader } from '@/lib/use-loader';

/** Shared workspaces and projects of an organization. */
export function OrganizationWorkspaces({ org, userId }: { org: Organization; userId: number | null }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [visibility, setVisibility] = useState<'private' | 'organization'>('organization');
  const [projectName, setProjectName] = useState<Record<number, string>>({});
  const [created, setCreated] = useState<Record<number, string[]>>({});
  const workspaces = useLoader((req) => listOrgWorkspaces(req, org.id), [org.id]);
  const { busy, act } = useAction(setError);

  const create = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => createOrgWorkspace(r, org.id, { name: name.trim(), visibility }))) { setName(''); await workspaces.reload(); }
  };
  const addProject = async (workspaceId: number) => {
    const projectLabel = (projectName[workspaceId] ?? '').trim();
    if (!projectLabel) return;
    setError(null);
    if (await act(() => createOrgProject(r, org.id, workspaceId, projectLabel))) {
      setProjectName((p) => ({ ...p, [workspaceId]: '' }));
      setCreated((c) => ({ ...c, [workspaceId]: [...(c[workspaceId] ?? []), projectLabel] }));
    }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? workspaces.error} />
      {can(org, 'org:workspaces:create') ? (
        <Card title="New shared workspace">
          <form className="panel-row" onSubmit={(e) => void create(e)}>
            <label className="auth-label" htmlFor="ws-name">Name</label>
            <input id="ws-name" className="field-control" style={{ width: '14rem' }} value={name} onChange={(e) => setName(e.target.value)} required maxLength={255} />
            <label className="auth-label" htmlFor="ws-visibility">Visibility</label>
            <select id="ws-visibility" className="field-control" style={{ width: '14rem' }} value={visibility} onChange={(e) => setVisibility(e.target.value as 'private' | 'organization')}>
              <option value="organization">Every organization member</option>
              <option value="private">Invited members only</option>
            </select>
            <button type="submit" className="button-primary panel-button-sm" disabled={busy || !name.trim()}>Create</button>
          </form>
          <p className="panel-muted">Workspace data (projects, conversations, files) belongs to the organization and is visible only to its members.</p>
        </Card>
      ) : null}
      {workspaces.loading && !workspaces.data ? <Loading /> : null}
      {workspaces.data && workspaces.data.length === 0 ? <Empty>No shared workspaces yet.</Empty> : null}
      {(workspaces.data ?? []).map((ws) => (
        <Card key={ws.id} title={ws.name} actions={<Badge value={ws.visibility} />}>
          {can(org, 'org:content:write') ? (
            <div className="panel-row">
              <label className="auth-label" htmlFor={`project-${ws.id}`}>New project</label>
              <input id={`project-${ws.id}`} className="field-control" style={{ width: '14rem' }} value={projectName[ws.id] ?? ''}
                onChange={(e) => setProjectName((p) => ({ ...p, [ws.id]: e.target.value }))} maxLength={255} />
              <button type="button" className="button-secondary panel-button-sm" disabled={busy || !(projectName[ws.id] ?? '').trim()} onClick={() => void addProject(ws.id)}>Add project</button>
            </div>
          ) : null}
          {(created[ws.id] ?? []).length ? <p className="panel-muted">Created: {created[ws.id].join(', ')}. Open it from the project selector in the sidebar.</p> : null}
          {can(org, 'org:workspaces:manage') && (ws.owner_id === userId || org.role === 'owner' || org.role === 'admin') ? (
            <div className="panel-row">
              <label className="auth-label" htmlFor={`vis-${ws.id}`}>Visibility</label>
              <select id={`vis-${ws.id}`} className="field-control" style={{ width: '14rem' }} value={ws.visibility} disabled={busy}
                onChange={(e) => void act(() => setWorkspaceVisibility(r, org.id, ws.id, e.target.value as 'private' | 'organization')).then(() => workspaces.reload())}>
                <option value="organization">Every organization member</option>
                <option value="private">Invited members only</option>
              </select>
            </div>
          ) : null}
        </Card>
      ))}
    </div>
  );
}
