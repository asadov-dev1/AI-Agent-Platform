'use client';

import Link from 'next/link';
import type { ReactElement } from 'react';

import { WorkspaceSwitcher } from '@/components/layout/workspace-switcher';
import { isActive, type NavGroup } from '@/components/layout/nav-config';

/** Sidebar body shared by the desktop rail and the mobile drawer. */
export function SidebarNav({ groups, pathname, unread, onNavigate }: {
  groups: NavGroup[]; pathname: string; unread: number; onNavigate?: () => void;
}): ReactElement {
  return (
    <>
      <WorkspaceSwitcher onNavigate={onNavigate} />
      {groups.map((group) => (
        <div key={group.id} className="sidenav-group">
          <h2 className="sidenav-heading" id={`nav-${group.id}`}>{group.label}</h2>
          <ul className="sidenav-list" aria-labelledby={`nav-${group.id}`}>
            {group.items.map((item) => {
              const active = isActive(pathname, item.href);
              const badge = item.badge === 'unread' ? unread : 0;
              return (
                <li key={item.href}>
                  <Link href={item.href} onClick={onNavigate} aria-current={active ? 'page' : undefined}
                    className={`sidenav-link ${active ? 'sidenav-link-active' : ''}`}>
                    <span>{item.label}</span>
                    {badge > 0 ? <span className="nav-badge" aria-label={`${badge} unread`}>{badge > 99 ? '99+' : badge}</span> : null}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </>
  );
}
