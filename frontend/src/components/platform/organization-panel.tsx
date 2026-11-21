'use client';

import Link from 'next/link';

import { useState, type FormEvent, type ReactElement } from 'react';

import { OrganizationAudit, OrganizationPolicies, OrganizationSso, OrganizationUsage } from '@/components/platform/organization-admin';
import { BillingView } from '@/components/platform/billing-view';
import { OrganizationMembers } from '@/components/platform/organization-members';
import { OrganizationShared } from '@/components/platform/organization-shared';
import { OrganizationWorkspaces } from '@/components/platform/organization-workspaces';
import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage, tabListKeys } from '@/components/ui/panel';
import {
  acceptInvitation, can, createOrganization, declineInvitation, deleteOrganization, listMyInvitations,
  listOrganizations, type Organization,
} from '@/lib/api/organizations';
import { getMe } from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';

const TABS = [
  { id: 'overview', label: 'Overview', permission: 'org:read' },
  { id: 'members', label: 'Members', permission: 'org:members:read' },
  { id: 'workspaces', label: 'Workspaces', permission: 'org:content:read' },
  { id: 'shared', label: 'Shared', permission: 'org:content:read' },
  { id: 'policies', label: 'Policies & security', permission: 'org:read' },
  { id: 'usage', label: 'Usage & quota', permission: 'org:usage:read' },
  { id: 'audit', label: 'Audit', permission: 'org:audit:read' },
  { id: 'billing', label: 'Billing', permission: 'org:billing:read' },
  { id: 'sso', label: 'Single sign-on', permission: 'org:sso:manage' },
] as const;
type Tab = (typeof TABS)[number]['id'];

function Overview({ org, onDeleted }: { org: Organization; onDeleted: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [slug, setSlug] = useState('');
  const [password, setPassword] = useState('');
  const { busy, act } = useAction(setError);
  const remove = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => deleteOrganization(r, org.id, slug.trim(), password))) onDeleted();
  };
  return (
    <div className="panel-stack">
      <Card title={org.name}>
        <p className="panel-muted">Slug <code className="panel-mono">{org.slug}</code> · created {formatDate(org.created_at)} · your role <Badge value={org.role} /></p>
        <p className="panel-muted">
          {org.require_mfa ? 'Multi-factor authentication is required. ' : ''}
          {org.session_max_age_hours ? `Sessions last at most ${org.session_max_age_hours} hours. ` : ''}
          Your permissions: {org.permissions.length}.
        </p>
      </Card>
      {can(org, 'org:delete') ? (
        <Card title="Delete organization">
          <ErrorNote message={error} />
          <form className="panel-row" onSubmit={(e) => void remove(e)} aria-label="Delete organization">
            <label className="auth-label" htmlFor="delete-slug">Type “{org.slug}” to confirm</label>
            <input id="delete-slug" className="field-control" style={{ width: '12rem' }} value={slug} onChange={(e) => setSlug(e.target.value)} required />
            <label className="auth-label" htmlFor="delete-password">Your password</label>
            <input id="delete-password" className="field-control" type="password" autoComplete="current-password" style={{ width: '12rem' }} value={password} onChange={(e) => setPassword(e.target.value)} required />
            <button type="submit" className="button-secondary panel-button-sm" disabled={busy || slug !== org.slug || !password}>Delete</button>
          </form>
          <p className="panel-muted">The organization and everything in its workspaces becomes inaccessible to all members. Its audit history is retained.</p>
        </Card>
      ) : null}
    </div>
  );
}

/** Organization management: members, shared workspaces, policies, quotas, SSO and audit. */
export function OrganizationPanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab>('overview');
  const [name, setName] = useState('');
  const orgs = useLoader((req) => listOrganizations(req));
  const invitations = useLoader((req) => listMyInvitations(req));
  const me = useLoader((req) => getMe(req));
  const { busy, act } = useAction(setError);

  const list = orgs.data ?? [];
  const org = list.find((o) => o.id === selectedId) ?? list[0] ?? null;
  const visibleTabs = org ? TABS.filter((t) => can(org, t.permission)) : [];
  const activeTab = visibleTabs.some((t) => t.id === tab) ? tab : 'overview';

  const create = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    let createdId: number | null = null;
    if (await act(async () => { createdId = (await createOrganization(r, name.trim())).id; })) {
      setName(''); await orgs.reload(); setSelectedId(createdId); setTab('overview');
    }
  };

  return (
    <PanelPage title="Organizations" description="Teams with shared workspaces, role-based access, policies, quotas, single sign-on and an audit trail.">
      <ErrorNote message={error ?? orgs.error} />

      {invitations.data && invitations.data.length > 0 ? (
        <Card title="Invitations for you">
          {invitations.data.map((i) => (
            <div key={i.id} className="panel-row">
              <span><strong>{i.organization_name}</strong> invites you as <Badge value={i.role} /> · expires {formatDate(i.expires_at)}</span>
              <button type="button" className="button-primary panel-button-sm" disabled={busy}
                onClick={() => void act(() => acceptInvitation(r, i.id)).then(async () => { await orgs.reload(); await invitations.reload(); })}>Accept</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                onClick={() => void act(() => declineInvitation(r, i.id)).then(() => invitations.reload())}>Decline</button>
            </div>
          ))}
        </Card>
      ) : null}

      {orgs.loading && !orgs.data ? <Loading /> : null}
      {orgs.data && list.length === 0 ? <Empty>You are not in an organization yet. Create one below or accept an invitation.</Empty> : null}

      <div className="panel-row">
        {list.length > 0 ? (
          <>
            <label className="auth-label" htmlFor="org-select">Organization</label>
            <select id="org-select" className="field-control" style={{ width: '16rem' }} value={org?.id ?? ''} onChange={(e) => { setSelectedId(Number(e.target.value)); setTab('overview'); }}>
              {list.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
            </select>
          </>
        ) : null}
        <form className="panel-row" onSubmit={(e) => void create(e)} aria-label="Create organization">
          <label className="auth-label" htmlFor="org-new">New organization</label>
          <input id="org-new" className="field-control" style={{ width: '14rem' }} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} minLength={2} required />
          <button type="submit" className="button-primary panel-button-sm" disabled={busy || name.trim().length < 2}>Create</button>
        </form>
      </div>

      {org ? (
        <>
          <div role="tablist" onKeyDown={tabListKeys} aria-label="Organization sections" className="panel-row">
            {visibleTabs.map((t) => (
              <button key={t.id} type="button" role="tab" id={`org-tab-${t.id}`} aria-selected={activeTab === t.id} aria-controls="org-tabpanel"
                className={activeTab === t.id ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} onClick={() => setTab(t.id)}>{t.label}</button>
            ))}
          </div>
          <div role="tabpanel" id="org-tabpanel" aria-labelledby={`org-tab-${activeTab}`}>
            {activeTab === 'overview' ? <Overview org={org} onDeleted={() => { setSelectedId(null); void orgs.reload(); }} /> : null}
            {activeTab === 'members' ? <OrganizationMembers org={org} userId={me.data?.id ?? null} onChanged={() => void orgs.reload()} /> : null}
            {activeTab === 'workspaces' ? <OrganizationWorkspaces org={org} userId={me.data?.id ?? null} /> : null}
            {activeTab === 'shared' ? <OrganizationShared org={org} userId={me.data?.id ?? null} /> : null}
            {activeTab === 'policies' ? <OrganizationPolicies org={org} onChanged={() => void orgs.reload()} /> : null}
            {activeTab === 'usage' ? <OrganizationUsage org={org} /> : null}
            {activeTab === 'audit' ? <OrganizationAudit org={org} /> : null}
            {activeTab === 'billing' ? <BillingView orgId={org.id} canManage={can(org, 'org:billing:manage') || org.owner_id === me.data?.id} /> : null}
            {activeTab === 'sso' ? <OrganizationSso org={org} /> : null}
          </div>
        </>
      ) : null}

      <p className="panel-muted">Two-factor authentication and active sessions moved to <Link href="/settings">Settings</Link>.</p>
    </PanelPage>
  );
}
