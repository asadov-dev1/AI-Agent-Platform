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
  // A selection made elsewhere (e.g. creating a workspace/project on
  // /workspaces) can reference an id this switcher's list predates. Refetch
  // once for that id before treating it as stale; otherwise a fresh
  // selection was dropped the moment it was made.
  // *FetchedFor records which selected id the last fetch was made for; the
  // derived *RefetchFor key changes (and triggers a fetch) only when the
  // selection names an id the current list lacks and was not fetched for.
  const [workspacesFetchedFor, setWorkspacesFetchedFor] = useState<number | null>(null);
  const [projectsFetchedFor, setProjectsFetchedFor] = useState<number | null>(null);
  const workspaceMissing = workspaces !== null && selectedWorkspaceId !== null
    && !workspaces.some((w) => w.id === selectedWorkspaceId);
  const workspaceRefetchFor = workspaceMissing ? selectedWorkspaceId : workspacesFetchedFor;
  const projectMissing = projectsState.workspaceId === selectedWorkspaceId && selectedProjectId !== null
    && !projectsState.items.some((p) => p.id === selectedProjectId);
  const projectRefetchFor = projectMissing ? selectedProjectId : projectsFetchedFor;
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    const forId = workspaceRefetchFor;
    listWorkspaces(requestAuthenticated, { limit: 100 })
      .then((data) => { if (!cancelled) { setWorkspaces(data); setWorkspacesFetchedFor(forId); setError(false); } })
      .catch(() => { if (!cancelled) { setWorkspaces([]); setWorkspacesFetchedFor(forId); setError(true); } });
    return () => { cancelled = true; };
  }, [isAuthenticated, requestAuthenticated, workspaceRefetchFor]);

  // Pick the first workspace when none (or a stale/foreign one) is selected.
  useEffect(() => {
    if (!workspaces) return;
    if (workspaceMissing && workspacesFetchedFor !== selectedWorkspaceId) return; // refetch pending
    if (workspaces.length === 0) return;
    if (selectedWorkspaceId === null || !workspaces.some((w) => w.id === selectedWorkspaceId)) {
      setSelectedWorkspaceId(workspaces[0].id);
      setSelectedProjectId(null);
    }
  }, [workspaces, workspaceMissing, workspacesFetchedFor, selectedWorkspaceId, setSelectedWorkspaceId, setSelectedProjectId]);

  useEffect(() => {
    if (!isAuthenticated || selectedWorkspaceId === null) return;
    let cancelled = false;
    const workspaceId = selectedWorkspaceId;
    const forId = projectRefetchFor;
    listProjects(requestAuthenticated, { workspaceId, limit: 100 })
      .then((items) => { if (!cancelled) { setProjectsState({ workspaceId, items }); setProjectsFetchedFor(forId); } })
      .catch(() => { if (!cancelled) { setProjectsState({ workspaceId, items: [] }); setProjectsFetchedFor(forId); } });
    return () => { cancelled = true; };
  }, [isAuthenticated, requestAuthenticated, selectedWorkspaceId, projectRefetchFor]);

  const projectsLoaded = projectsState.workspaceId === selectedWorkspaceId;
  const projects = useMemo(() => (projectsLoaded ? projectsState.items : []), [projectsLoaded, projectsState.items]);

  // Drop a project selection that does not belong to the active workspace.
  useEffect(() => {
    // Drop only after a fetch made for this very id still lacks it.
    if (projectMissing && projectsFetchedFor === selectedProjectId) setSelectedProjectId(null);
  }, [projectMissing, projectsFetchedFor, selectedProjectId, setSelectedProjectId]);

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
