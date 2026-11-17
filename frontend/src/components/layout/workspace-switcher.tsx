'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { listProjects, listWorkspaces } from '@/lib/api/workspaces';
import type { ProjectItem, WorkspaceItem } from '@/types/api';

/**
 * Compact active workspace/project selector. Creation and management live on
 * /workspaces; this only chooses the context the rest of the app uses.
 */
export function WorkspaceSwitcher({ onNavigate }: { onNavigate?: () => void }): ReactElement {
  const { isAuthenticated, requestAuthenticated } = useAuth();
  const { selectedWorkspaceId, selectedProjectId, setSelectedWorkspaceId, setSelectedProjectId } = useWorkspaceProject();
  const [workspaces, setWorkspaces] = useState<WorkspaceItem[] | null>(null);
  const [projectsState, setProjectsState] = useState<{ workspaceId: number | null; items: ProjectItem[] }>({ workspaceId: null, items: [] });
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    listWorkspaces(requestAuthenticated, { limit: 100 })
      .then((data) => { if (!cancelled) { setWorkspaces(data); setError(false); } })
      .catch(() => { if (!cancelled) { setWorkspaces([]); setError(true); } });
    return () => { cancelled = true; };
  }, [isAuthenticated, requestAuthenticated]);

  // Pick the first workspace when none (or a stale/foreign one) is selected.
  useEffect(() => {
    if (!workspaces || workspaces.length === 0) return;
    if (selectedWorkspaceId === null || !workspaces.some((w) => w.id === selectedWorkspaceId)) {
      setSelectedWorkspaceId(workspaces[0].id);
      setSelectedProjectId(null);
    }
  }, [workspaces, selectedWorkspaceId, setSelectedWorkspaceId, setSelectedProjectId]);

  useEffect(() => {
    if (!isAuthenticated || selectedWorkspaceId === null) return;
    let cancelled = false;
    const workspaceId = selectedWorkspaceId;
    listProjects(requestAuthenticated, { workspaceId, limit: 100 })
      .then((items) => { if (!cancelled) setProjectsState({ workspaceId, items }); })
      .catch(() => { if (!cancelled) setProjectsState({ workspaceId, items: [] }); });
    return () => { cancelled = true; };
  }, [isAuthenticated, requestAuthenticated, selectedWorkspaceId]);

  const projectsLoaded = projectsState.workspaceId === selectedWorkspaceId;
  const projects = useMemo(() => (projectsLoaded ? projectsState.items : []), [projectsLoaded, projectsState.items]);

  // Drop a project selection that does not belong to the active workspace.
  useEffect(() => {
    if (projectsLoaded && selectedProjectId !== null && !projects.some((p) => p.id === selectedProjectId)) {
      setSelectedProjectId(null);
    }
  }, [projectsLoaded, projects, selectedProjectId, setSelectedProjectId]);

  if (workspaces === null) return <div className="switcher" aria-busy="true"><span className="panel-muted">Loading workspaces…</span></div>;

  if (workspaces.length === 0) {
    return (
      <div className="switcher">
        <span className="panel-muted">{error ? 'Workspaces unavailable.' : 'No workspace yet.'}</span>
        <Link href="/workspaces" className="switcher-manage" onClick={onNavigate}>Create a workspace</Link>
      </div>
    );
  }

  return (
    <div className="switcher">
      <label className="switcher-field">
        <span className="switcher-label">Workspace</span>
        <select className="switcher-select" value={selectedWorkspaceId ?? ''}
          onChange={(e) => { setSelectedWorkspaceId(Number(e.target.value)); setSelectedProjectId(null); }}>
          {workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
        </select>
      </label>
      <label className="switcher-field">
        <span className="switcher-label">Project</span>
        <select className="switcher-select" value={selectedProjectId ?? ''} disabled={!projectsLoaded}
          onChange={(e) => setSelectedProjectId(e.target.value ? Number(e.target.value) : null)}>
          <option value="">{projectsLoaded ? (projects.length ? 'No project' : 'No projects') : 'Loading…'}</option>
          {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      </label>
      <Link href="/workspaces" className="switcher-manage" onClick={onNavigate}>Manage workspaces</Link>
    </div>
  );
}
