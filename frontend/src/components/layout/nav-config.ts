/**
 * Single source of truth for authenticated navigation. The desktop sidebar
 * and the mobile drawer both render these groups, so a page is added once.
 * Visibility here is presentation only; the server enforces every permission.
 */
export interface NavItem {
  href: string;
  label: string;
  /** Badge source key, filled in by the shell. */
  badge?: 'unread';
  /** Only shown when the user holds this permission. */
  permission?: string;
}

export interface NavGroup {
  id: string;
  label: string;
  items: NavItem[];
}

export const NAV_GROUPS: NavGroup[] = [
  {
    id: 'work',
    label: 'Work',
    items: [
      { href: '/chat', label: 'Chat' },
      { href: '/files', label: 'Files' },
      { href: '/memory', label: 'Memory' },
      { href: '/research', label: 'Research Lab' },
      { href: '/code', label: 'Coding Workspace' },
      { href: '/browser', label: 'Browser' },
    ],
  },
  {
    id: 'automate',
    label: 'Automate',
    items: [
      { href: '/agents', label: 'Agents' },
      { href: '/workflows', label: 'Workflows' },
      { href: '/approvals', label: 'Approvals' },
      { href: '/goals', label: 'Goals' },
      { href: '/proactive', label: 'Proactive' },
      { href: '/control-center', label: 'Control center' },
      { href: '/operations', label: 'Uncertain actions' },
      { href: '/evaluations', label: 'Evaluations' },
    ],
  },
  {
    id: 'workspace',
    label: 'Workspace',
    items: [
      { href: '/workspaces', label: 'Workspaces & projects' },
      { href: '/organizations', label: 'Organizations' },
      { href: '/marketplace', label: 'Marketplace' },
      { href: '/integrations', label: 'Integrations' },
      { href: '/notifications', label: 'Notifications', badge: 'unread' },
      { href: '/devices', label: 'Devices' },
      { href: '/extension', label: 'Browser extension' },
    ],
  },
  {
    id: 'account',
    label: 'Account',
    items: [
      { href: '/settings', label: 'Settings' },
      { href: '/billing', label: 'Billing' },
      { href: '/developer', label: 'Developer' },
      { href: '/metrics', label: 'Metrics' },
      { href: '/admin', label: 'Admin', permission: 'admin:system:read' },
      { href: '/super-admin', label: 'Super Admin', permission: 'superadmin:access' },
    ],
  },
];

/** True when `pathname` is the item's page or one of its sub-pages. */
export function isActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function visibleGroups(permissions: readonly string[]): NavGroup[] {
  return NAV_GROUPS
    .map((g) => ({ ...g, items: g.items.filter((i) => !i.permission || permissions.includes(i.permission)) }))
    .filter((g) => g.items.length > 0);
}

/** Label of the current page for the header (falls back to the app name). */
export function currentLabel(pathname: string): string {
  for (const g of NAV_GROUPS) for (const i of g.items) if (isActive(pathname, i.href)) return i.label;
  return 'AI Agent Platform';
}
