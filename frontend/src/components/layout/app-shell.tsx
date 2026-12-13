'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useEffect, useRef, useState, type ReactElement, type ReactNode } from 'react';

import { AppAnnouncement } from '@/components/layout/app-announcement';
import { SidebarNav } from '@/components/layout/app-sidebar';
import { currentLabel, visibleGroups } from '@/components/layout/nav-config';
import { useAuth } from '@/components/providers/auth-provider';
import { getMe, getUnreadCount } from '@/lib/api/platform';

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function BrandLockup({ onNavigate }: { onNavigate?: () => void }): ReactElement {
  return (
    <Link className="brand-lockup" href="/chat" aria-label="AI Agent Platform — go to chat" onClick={onNavigate}>
      <span className="brand-mark" aria-hidden="true">AI</span>
      <span>
        <span className="brand-name">AI Agent Platform</span>
        <span className="brand-caption">Operations workspace</span>
      </span>
    </Link>
  );
}

export function AppShell({ children }: { children: ReactNode }): ReactElement {
  const pathname = usePathname();
  const router = useRouter();
  const { status, isAuthenticated, requestAuthenticated, logout } = useAuth();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [unread, setUnread] = useState(0);
  const [permissions, setPermissions] = useState<string[]>([]);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLDivElement>(null);
  const wasOpenRef = useRef(false);

  // Unread badge (polled while the tab is visible) and permission-gated
  // entries. The server enforces every permission again; this only decides
  // what to SHOW.
  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    void getMe(requestAuthenticated)
      .then((me) => {
        if (cancelled) return;
        // A forced reset (or first super-admin login): the API refuses
        // everything else until the password is replaced.
        if (me?.must_change_password) { router.replace('/account/password'); return; }
        setPermissions(Array.isArray(me?.permissions) ? me.permissions : []);
      })
      .catch(() => undefined);
    const poll = () => {
      if (document.visibilityState !== 'visible') return;
      void getUnreadCount(requestAuthenticated)
        .then((result) => { if (!cancelled) setUnread(result.unread); })
        .catch(() => undefined);
    };
    poll();
    const timer = window.setInterval(poll, 20000);
    document.addEventListener('visibilitychange', poll);
    return () => { cancelled = true; window.clearInterval(timer); document.removeEventListener('visibilitychange', poll); };
  }, [isAuthenticated, requestAuthenticated, router]);

  // Drawer: focus the first control on open, trap Tab, close on Escape,
  // lock background scroll, and return focus to the menu button on close
  // (only after it was actually open — never steal focus on page load).
  useEffect(() => {
    if (!drawerOpen) {
      if (wasOpenRef.current) menuButtonRef.current?.focus();
      wasOpenRef.current = false;
      return;
    }
    wasOpenRef.current = true;
    const panel = drawerRef.current;
    const focusables = () => Array.from(panel?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []).filter((el) => el.offsetParent !== null);
    focusables()[0]?.focus();
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); setDrawerOpen(false); return; }
      if (event.key !== 'Tab') return;
      const items = focusables();
      if (items.length === 0) { event.preventDefault(); return; }
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = previousOverflow; };
  }, [drawerOpen]);

  // Close the drawer when the viewport grows to the desktop layout.
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(min-width: 1024px)');
    const onChange = () => { if (mq.matches) setDrawerOpen(false); };
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const handleLogout = async (): Promise<void> => {
    setDrawerOpen(false);
    await logout();
    router.push('/login');
  };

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

  const groups = visibleGroups(permissions);
  const closeDrawer = () => setDrawerOpen(false);

  return (
    <div className="workspace-shell">
      <a className="skip-link" href="#main-content">Skip to content</a>

      <aside className="workspace-sidebar" aria-label="Primary">
        <div className="workspace-sidebar-brand"><BrandLockup /></div>
        <nav className="workspace-sidebar-nav" aria-label="Main navigation">
          <SidebarNav groups={groups} pathname={pathname} unread={unread} />
        </nav>
        <div className="workspace-sidebar-footer">
          <button type="button" onClick={() => void handleLogout()} className="button-quiet sidenav-signout">Sign out</button>
        </div>
      </aside>

      <div className="workspace-frame">
        <header className="workspace-header">
          <div className="workspace-header-inner">
            <button
              ref={menuButtonRef}
              type="button"
              aria-label="Open navigation"
              aria-expanded={drawerOpen}
              aria-controls="workspace-mobile-navigation"
              className="mobile-menu-button"
              onClick={() => setDrawerOpen(true)}
            >
              <span aria-hidden="true">☰</span>
            </button>
            <div className="workspace-header-brand"><BrandLockup /></div>
            <p className="workspace-header-title" aria-hidden="true">{currentLabel(pathname)}</p>
            <div className="workspace-header-actions">
              <Link href="/notifications" className="header-icon-link"
                aria-label={unread > 0 ? `Notifications, ${unread} unread` : 'Notifications'}>
                <span aria-hidden="true">🔔</span>
                {unread > 0 ? <span className="nav-badge" aria-hidden="true">{unread > 99 ? '99+' : unread}</span> : null}
              </Link>
              <button type="button" onClick={() => void handleLogout()} className="button-quiet workspace-signout">Sign out</button>
            </div>
          </div>
        </header>

        <AppAnnouncement />
        <main id="main-content" className="workspace-content" tabIndex={-1}>{children}</main>
      </div>

      {drawerOpen ? (
        <div className="workspace-mobile-overlay" onClick={closeDrawer}>
          <div
            ref={drawerRef}
            id="workspace-mobile-navigation"
            className="workspace-mobile-panel"
            role="dialog"
            aria-modal="true"
            aria-label="Navigation"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="workspace-mobile-head">
              <BrandLockup onNavigate={closeDrawer} />
              <button type="button" onClick={closeDrawer} className="mobile-menu-button mobile-menu-close" aria-label="Close navigation">
                <span aria-hidden="true">×</span>
              </button>
            </div>
            <nav className="workspace-sidebar-nav" aria-label="Main navigation">
              <SidebarNav groups={groups} pathname={pathname} unread={unread} onNavigate={closeDrawer} />
            </nav>
            <div className="workspace-mobile-logout">
              <button type="button" onClick={() => void handleLogout()} className="button-secondary">Sign out</button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
