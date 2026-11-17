'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useEffect, useRef, useState, type ReactElement, type ReactNode } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { listWorkspaces, createWorkspace, listProjects, createProject } from '@/lib/api/workspaces';
import { getMe, getUnreadCount } from '@/lib/api/platform';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';

interface AppShellProps {
  children: ReactNode;
}

export function AppShell({ children }: AppShellProps): ReactElement {
  const pathname = usePathname();
  const router = useRouter();
  const { status, isAuthenticated, requestAuthenticated, logout } = useAuth();
  const { selectedWorkspaceId, selectedProjectId, setSelectedWorkspaceId, setSelectedProjectId } = useWorkspaceProject();
  const [workspaces, setWorkspaces] = useState<Array<{ id: number; name: string; description: string | null; member_role?: string }>>([]);
  const [projectsState, setProjectsState] = useState<{ workspaceId: number | null; items: Array<{ id: number; name: string; description: string | null; member_role?: string }> }>({ workspaceId: null, items: [] });
  const projects = projectsState.workspaceId === selectedWorkspaceId ? projectsState.items : [];
  const isLoadingProjects = selectedWorkspaceId !== null && projectsState.workspaceId !== selectedWorkspaceId;
  const setProjects = (update: (prev: typeof projectsState.items) => typeof projectsState.items) =>
    setProjectsState((prev) => ({ workspaceId: prev.workspaceId, items: update(prev.items) }));
  const [isLoadingWorkspaces, setIsLoadingWorkspaces] = useState(true);
  const [showCreateWorkspace, setShowCreateWorkspace] = useState(false);
  const [showCreateProject, setShowCreateProject] = useState(false);
  const [newWorkspaceName, setNewWorkspaceName] = useState('');
  const [newProjectName, setNewProjectName] = useState('');
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const mobileMenuButtonRef = useRef<HTMLButtonElement>(null);
  const mobilePanelRef = useRef<HTMLDivElement>(null);
  const focusableElementsRef = useRef<HTMLElement[]>([]);
  const firstFocusableRef = useRef<HTMLElement | null>(null);
  const lastFocusableRef = useRef<HTMLElement | null>(null);

  const [unread, setUnread] = useState(0);
  const [canAdmin, setCanAdmin] = useState(false);

  // Unread-notification badge (polled while the tab is visible) and the
  // admin entry. The server enforces every permission again; this only
  // decides what to SHOW.
  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    void getMe(requestAuthenticated)
      .then((me) => { if (!cancelled) setCanAdmin(me.permissions.includes('admin:system:read')); })
      .catch(() => undefined);
    const poll = () => {
      if (document.visibilityState !== 'visible') return;
      void getUnreadCount(requestAuthenticated)
        .then((result) => { if (!cancelled) setUnread(result.unread); })
        .catch(() => undefined);
    };
    poll();
    const timer = window.setInterval(poll, 20000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [isAuthenticated, requestAuthenticated]);

  const navItems = [
    { href: '/chat', label: 'Chat', active: pathname.startsWith('/chat'), badge: 0 },
    { href: '/files', label: 'Files', active: pathname.startsWith('/files'), badge: 0 },
    { href: '/memory', label: 'Memory', active: pathname.startsWith('/memory'), badge: 0 },
    { href: '/workspaces', label: 'Workspaces', active: pathname.startsWith('/workspaces'), badge: 0 },
    { href: '/marketplace', label: 'Marketplace', active: pathname.startsWith('/marketplace'), badge: 0 },
    { href: '/agents', label: 'Agents', active: pathname.startsWith('/agents'), badge: 0 },
    { href: '/goals', label: 'Goals', active: pathname.startsWith('/goals'), badge: 0 },
    { href: '/proactive', label: 'Proactive', active: pathname.startsWith('/proactive'), badge: 0 },
    { href: '/control-center', label: 'Control center', active: pathname.startsWith('/control-center'), badge: 0 },
    { href: '/research', label: 'Research Lab', active: pathname.startsWith('/research'), badge: 0 },
    { href: '/code', label: 'Coding Workspace', active: pathname.startsWith('/code'), badge: 0 },
    { href: '/browser', label: 'Browser', active: pathname.startsWith('/browser'), badge: 0 },
    { href: '/workflows', label: 'Workflows', active: pathname.startsWith('/workflows'), badge: 0 },
    { href: '/evaluations', label: 'Evaluations', active: pathname.startsWith('/evaluations'), badge: 0 },
    { href: '/notifications', label: 'Notifications', active: pathname.startsWith('/notifications'), badge: unread },
    { href: '/devices', label: 'Devices', active: pathname.startsWith('/devices'), badge: 0 },
    { href: '/extension', label: 'Browser extension', active: pathname.startsWith('/extension'), badge: 0 },
    { href: '/organizations', label: 'Organizations', active: pathname.startsWith('/organizations'), badge: 0 },
    { href: '/billing', label: 'Billing', active: pathname.startsWith('/billing'), badge: 0 },
    { href: '/developer', label: 'Developer', active: pathname.startsWith('/developer'), badge: 0 },
    { href: '/metrics', label: 'Metrics', active: pathname.startsWith('/metrics'), badge: 0 },
    ...(canAdmin ? [{ href: '/admin', label: 'Admin', active: pathname.startsWith('/admin'), badge: 0 }] : []),
  ];

  const handleLogout = async (): Promise<void> => {
    await logout();
    router.push('/login');
  };

  // Initialize workspaces on mount, only after authentication is resolved.
  // During the initial token-hydration window (status === 'loading') or when
  // the user is unauthenticated, skip the fetch entirely to avoid throwing
  // "Authentication required" from requestAuthenticated before a token exists.
  useEffect(() => {
    if (!isAuthenticated) return;

    let mounted = true;

    async function load() {
      setIsLoadingWorkspaces(true);
      try {
        const data = await listWorkspaces(requestAuthenticated);
        if (!mounted) return;
        setWorkspaces(data);
      } catch (error) {
        if (!mounted) return;
        console.error('Failed to load workspaces:', error);
      } finally {
        if (mounted) {
          setIsLoadingWorkspaces(false);
        }
      }
    }

    load();

    return () => {
      mounted = false;
    };
  }, [requestAuthenticated, isAuthenticated]);


  const handleWorkspaceSelect = (workspaceId: number) => {
    if (workspaceId === selectedWorkspaceId) return;
    setSelectedWorkspaceId(workspaceId);
    setSelectedProjectId(null);
  };

  const handleCreateWorkspace = async () => {
    if (!newWorkspaceName.trim()) return;
    try {
      const workspace = await createWorkspace(requestAuthenticated, {
        name: newWorkspaceName.trim(),
        description: null,
      });
      setWorkspaces((prev) => [...prev, workspace]);
      setSelectedWorkspaceId(workspace.id);
      setNewWorkspaceName('');
      setShowCreateWorkspace(false);
    } catch (error) {
      console.error('Failed to create workspace:', error);
    }
  };

  const handleCreateProject = async () => {
    if (!newProjectName.trim() || selectedWorkspaceId === null) return;
    try {
      const project = await createProject(requestAuthenticated, {
        name: newProjectName.trim(),
        description: null,
      }, selectedWorkspaceId);
      setProjects((prev) => [...prev, project]);
      setSelectedProjectId(project.id);
      setNewProjectName('');
      setShowCreateProject(false);
    } catch (error) {
      console.error('Failed to create project:', error);
    }
  };

  const updateFocusableElements = () => {
    if (!mobilePanelRef.current) return;
    const elements = Array.from(
      mobilePanelRef.current.querySelectorAll<HTMLElement>(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
      )
    ).filter((el) => el.offsetParent !== null);
    focusableElementsRef.current = elements;
    firstFocusableRef.current = elements[0] ?? null;
    lastFocusableRef.current = elements[elements.length - 1] ?? null;
  };

  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (!sidebarOpen) return;

    if (event.key === 'Escape') {
      event.preventDefault();
      closeSidebar();
      return;
    }

    if (event.key === 'Tab') {
      if (focusableElementsRef.current.length === 0) {
        event.preventDefault();
        return;
      }

      if (event.shiftKey) {
        if (document.activeElement === firstFocusableRef.current) {
          event.preventDefault();
          lastFocusableRef.current?.focus();
        }
      } else {
        if (document.activeElement === lastFocusableRef.current) {
          event.preventDefault();
          firstFocusableRef.current?.focus();
        }
      }
    }
  };

  const openSidebar = () => {
    setSidebarOpen(true);
  };

  const closeSidebar = () => {
    setSidebarOpen(false);
  };

  useEffect(() => {
    if (sidebarOpen) {
      const timer = window.setTimeout(() => {
        updateFocusableElements();
        firstFocusableRef.current?.focus();
      }, 0);
      return () => window.clearTimeout(timer);
    } else {
      mobileMenuButtonRef.current?.focus();
    }
  }, [sidebarOpen]);

  // Select the first workspace when none (or a stale/foreign one) is selected.
  useEffect(() => {
    if (isLoadingWorkspaces || workspaces.length === 0) return;
    if (selectedWorkspaceId === null || !workspaces.some((w) => w.id === selectedWorkspaceId)) {
      setSelectedWorkspaceId(workspaces[0].id);
      setSelectedProjectId(null);
    }
  }, [workspaces, isLoadingWorkspaces, selectedWorkspaceId, setSelectedWorkspaceId, setSelectedProjectId]);

  // Load the projects of the selected workspace (also on first load and
  // after navigation, not only on click).
  useEffect(() => {
    if (!isAuthenticated || selectedWorkspaceId === null) return;
    let cancelled = false;
    const workspaceId = selectedWorkspaceId;
    listProjects(requestAuthenticated, { workspaceId: selectedWorkspaceId })
      .then((data) => {
        if (cancelled) return;
        setProjectsState({ workspaceId, items: data });
        if (selectedProjectId !== null && !data.some((p) => p.id === selectedProjectId)) setSelectedProjectId(null);
      })
      .catch(() => { if (!cancelled) setProjectsState({ workspaceId, items: [] }); });
    return () => { cancelled = true; };
    // selectedProjectId intentionally omitted: only re-fetch when the workspace changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated, requestAuthenticated, selectedWorkspaceId]);

  if (status === 'loading') {
    return (
      <div className="session-loading-shell" role="status" aria-live="polite">
        <div className="session-loading-indicator">
          <span className="session-loading-dot" aria-hidden="true" />
          Loading session…
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <>{children}</>;
  }

  return (
    <div className="workspace-shell">
      <div className="workspace-frame">
        <header className="workspace-header">
          <div className="workspace-header-inner">
            <Link className="brand-lockup" href="/chat" aria-label="AI Agent Platform workspace">
              <span className="brand-mark" aria-hidden="true">AI</span>
              <span>
                <span className="brand-name">AI Agent Platform</span>
                <span className="brand-caption">Operations workspace</span>
              </span>
            </Link>

            <nav className="workspace-nav" aria-label="Workspace navigation">
              {navItems.map((item) => (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={item.active ? 'page' : undefined}
                  className={`workspace-nav-link ${item.active ? 'workspace-nav-link-active' : ''}`}
                >
                  {item.label}
                  {item.badge > 0 ? <span className="nav-badge" aria-label={`${item.badge} unread`}>{item.badge}</span> : null}
                </Link>
              ))}
            </nav>

            <button type="button" onClick={() => void handleLogout()} className="button-quiet workspace-signout">
              Sign out
            </button>

            <button
              ref={mobileMenuButtonRef}
              type="button"
              aria-label={sidebarOpen ? 'Close navigation' : 'Open navigation'}
              aria-expanded={sidebarOpen}
              aria-controls="workspace-mobile-navigation"
              className="mobile-menu-button"
              onClick={() => (sidebarOpen ? closeSidebar() : openSidebar())}
            >
              {sidebarOpen ? '×' : '☰'}
            </button>
          </div>
        </header>

        <main className="workspace-content">{children}</main>
      </div>

      <aside className="workspace-sidebar" aria-label="Workspaces and projects">
        <div className="workspace-sidebar-header">
          <span className="eyebrow">Workspaces</span>
          <button
            type="button"
            onClick={() => { setShowCreateWorkspace(true); setShowCreateProject(false); }}
            className="button-primary workspace-create-button"
            aria-expanded={showCreateWorkspace}
          >
            + Workspace
          </button>
        </div>

        {showCreateWorkspace ? (
          <div className="workspace-create-form">
            <input
              type="text"
              value={newWorkspaceName}
              onChange={(e) => setNewWorkspaceName(e.target.value)}
              placeholder="Workspace name"
              className="field-control"
              autoFocus
              maxLength={255}
              onKeyDown={(e) => { if (e.key === 'Enter') handleCreateWorkspace(); }}
            />
            <div className="workspace-create-actions">
              <button type="button" onClick={handleCreateWorkspace} className="button-primary" disabled={!newWorkspaceName.trim()}>
                Create
              </button>
              <button type="button" onClick={() => setShowCreateWorkspace(false)} className="button-quiet">
                Cancel
              </button>
            </div>
          </div>
        ) : null}

        <div className="workspace-list" role="list" aria-label="Workspaces">
          {isLoadingWorkspaces ? (
            <div className="loading-state">Loading workspaces…</div>
          ) : workspaces.length === 0 ? (
            <div className="empty-state workspace-empty">
              No workspaces yet. Create one to get started.
            </div>
          ) : (
            workspaces.map((ws) => (
              <button
                key={ws.id}
                type="button"
                onClick={() => handleWorkspaceSelect(ws.id)}
                className={`workspace-item ${selectedWorkspaceId === ws.id ? 'workspace-item-active' : ''}`}
                aria-current={selectedWorkspaceId === ws.id ? 'true' : undefined}
              >
                <div className="workspace-item-main">
                  <span className="workspace-item-name">{ws.name}</span>
                  <span className="workspace-item-role">{ws.member_role ?? 'member'}</span>
                </div>
              </button>
            ))
          )}
        </div>

        {selectedWorkspaceId !== null ? (
          <>
            <div className="workspace-sidebar-divider" />
            <div className="workspace-sidebar-header">
              <span className="eyebrow">Projects</span>
              <button
                type="button"
                onClick={() => { setShowCreateProject(true); setShowCreateWorkspace(false); }}
                className="button-primary workspace-create-button"
                aria-expanded={showCreateProject}
                disabled={!selectedWorkspaceId}
              >
                + Project
              </button>
            </div>

            {showCreateProject ? (
              <div className="workspace-create-form">
                <input
                  type="text"
                  value={newProjectName}
                  onChange={(e) => setNewProjectName(e.target.value)}
                  placeholder="Project name"
                  className="field-control"
                  autoFocus
                  maxLength={255}
                  onKeyDown={(e) => { if (e.key === 'Enter') handleCreateProject(); }}
                />
                <div className="workspace-create-actions">
                  <button type="button" onClick={handleCreateProject} className="button-primary" disabled={!newProjectName.trim()}>
                    Create
                  </button>
                  <button type="button" onClick={() => setShowCreateProject(false)} className="button-quiet">
                    Cancel
                  </button>
                </div>
              </div>
            ) : null}

            <div className="workspace-list" role="list" aria-label="Projects">
              {isLoadingProjects ? (
                <div className="loading-state">Loading projects…</div>
              ) : projects.length === 0 ? (
                <div className="empty-state workspace-empty">
                  No projects yet. Create one to get started.
                </div>
              ) : (
                projects.map((proj) => (
                  <button
                    key={proj.id}
                    type="button"
                    onClick={() => setSelectedProjectId(proj.id)}
                    className={`workspace-item ${selectedProjectId === proj.id ? 'workspace-item-active' : ''}`}
                    aria-current={selectedProjectId === proj.id ? 'true' : undefined}
                  >
                    <div className="workspace-item-main">
                      <span className="workspace-item-name">{proj.name}</span>
                      <span className="workspace-item-role">{proj.member_role ?? 'member'}</span>
                    </div>
                  </button>
                ))
              )}
            </div>
          </>
        ) : null}

        <div className="workspace-sidebar-footer">
          <button type="button" onClick={() => void handleLogout()} className="button-quiet workspace-signout">
            Sign out
          </button>
        </div>
      </aside>

      {sidebarOpen ? (
        <div
          className="workspace-mobile-overlay"
          onClick={() => closeSidebar()}
          onKeyDown={handleKeyDown}
        >
          <nav
            ref={mobilePanelRef}
            id="workspace-mobile-navigation"
            className="workspace-mobile-panel"
            aria-label="Mobile workspace navigation"
            aria-modal="true"
            role="dialog"
            onClick={(event) => event.stopPropagation()}
            onKeyDown={handleKeyDown}
          >
            <div className="workspace-mobile-head">
              <span className="eyebrow">Workspace navigation</span>
              <button type="button" onClick={() => closeSidebar()} className="button-quiet">
                Close
              </button>
            </div>

            <div className="workspace-mobile-links">
              {navItems.map((item) => (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={item.active ? 'page' : undefined}
                  onClick={() => closeSidebar()}
                  className={`workspace-nav-link ${item.active ? 'workspace-nav-link-active' : ''}`}
                >
                  {item.label}
                  {item.badge > 0 ? <span className="nav-badge" aria-label={`${item.badge} unread`}>{item.badge}</span> : null}
                </Link>
              ))}
            </div>

            <div className="workspace-mobile-logout">
              <button type="button" onClick={() => void handleLogout()} className="button-secondary">
                Sign out
              </button>
            </div>
          </nav>
        </div>
      ) : null}
    </div>
  );
}