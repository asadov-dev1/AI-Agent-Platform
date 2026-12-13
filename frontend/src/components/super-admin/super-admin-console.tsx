'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState, type ReactElement } from 'react';

import { OpsPanel } from '@/components/platform/ops-panel';
import { AdminBilling } from '@/components/platform/billing-admin';
import { Moderation, ReportedReviews } from '@/components/platform/developer-publisher';
import { ProviderManagement } from '@/components/platform/provider-management';
import { useAuth } from '@/components/providers/auth-provider';
import { ConfirmDialog, type ConfirmRequest } from '@/components/super-admin/confirm';
import { SaAudit, SaInbox } from '@/components/super-admin/sa-audit';
import { SaContentManager } from '@/components/super-admin/sa-content';
import { SaDashboard } from '@/components/super-admin/sa-dashboard';
import { SaModels } from '@/components/super-admin/sa-models';
import { SaJobs, SaOrganizations } from '@/components/super-admin/sa-operations';
import { SaSettings } from '@/components/super-admin/sa-settings';
import { SaSupport } from '@/components/super-admin/sa-support';
import { SaUsers } from '@/components/super-admin/sa-users';
import { Loading, tabListKeys } from '@/components/ui/panel';
import { getMe } from '@/lib/api/platform';
import type { Me } from '@/types/platform';

const SECTIONS = [
  ['dashboard', 'Dashboard'], ['users', 'Users'], ['organizations', 'Organizations'], ['execution', 'Jobs & executions'],
  ['marketplace', 'Marketplace'], ['billing', 'Billing'], ['providers', 'AI providers'], ['operations', 'Health & alerts'],
  ['models', 'Models & routing'], ['support', 'Support access'], ['content', 'Docs & changelog'],
  ['settings', 'Global settings & announcements'], ['audit', 'Audit'], ['inbox', 'Inbox'],
] as const;
type Section = (typeof SECTIONS)[number][0];

/** The super-admin control center. Every control calls a backend endpoint
 * that enforces `superadmin:access` (or the admin permission it reuses);
 * hiding this page from other roles is convenience, not security. */
export function SuperAdminConsole(): ReactElement {
  const router = useRouter();
  const { status, isAuthenticated, requestAuthenticated, logout } = useAuth();
  const [me, setMe] = useState<Me | null>(null);
  const [denied, setDenied] = useState(false);
  const [section, setSection] = useState<Section>('dashboard');
  const [pending, setPending] = useState<ConfirmRequest | null>(null);

  useEffect(() => {
    if (status === 'unauthenticated') { router.replace('/login'); return; }
    if (!isAuthenticated) return;
    void getMe(requestAuthenticated).then((m) => {
      if (m.must_change_password) { router.replace('/account/password'); return; }
      setMe(m);
      setDenied(!m.permissions.includes('superadmin:access'));
    }).catch(() => setDenied(true));
  }, [status, isAuthenticated, requestAuthenticated, router]);

  if (denied) {
    return <main className="sa-denied"><h1 className="panel-title">Access denied</h1><p className="panel-muted">This area is for super administrators. The attempt has been recorded.</p><Link className="button-secondary" href="/chat">Back to the workspace</Link></main>;
  }
  if (!me) return <main className="sa-denied"><Loading what="Verifying access…" /></main>;

  return (
    <div className="sa-shell">
      <header className="sa-header">
        <div className="panel-row"><span className="brand-mark" aria-hidden="true">AI</span><strong>Super Admin Control Center</strong><span className="badge badge-bad">privileged</span></div>
        <div className="panel-row">
          <span className="panel-muted">{me.username}</span>
          <Link className="button-quiet" href="/settings">Account security (MFA)</Link>
          <Link className="button-quiet" href="/account/password">Change password</Link>
          <Link className="button-quiet" href="/chat">Workspace</Link>
          <button type="button" className="button-secondary" onClick={() => void logout()}>Sign out</button>
        </div>
      </header>
      <div className="sa-body">
        <nav className="sa-nav" aria-label="Control center sections">
          <div role="tablist" aria-orientation="vertical" onKeyDown={tabListKeys}>
            {SECTIONS.map(([key, label]) => (
              <button key={key} type="button" role="tab" id={`sa-tab-${key}`} aria-selected={section === key} aria-controls="sa-panel" tabIndex={section === key ? 0 : -1} onClick={() => setSection(key)}>{label}</button>
            ))}
          </div>
        </nav>
        <main id="sa-panel" role="tabpanel" aria-labelledby={`sa-tab-${section}`} className="sa-main">
          <h1 className="panel-title">{SECTIONS.find(([k]) => k === section)?.[1]}</h1>
          {section === 'dashboard' ? <SaDashboard /> : null}
          {section === 'users' ? <SaUsers confirm={setPending} selfId={me.id} /> : null}
          {section === 'organizations' ? <SaOrganizations confirm={setPending} /> : null}
          {section === 'execution' ? <SaJobs confirm={setPending} /> : null}
          {section === 'marketplace' ? <div className="panel-stack"><Moderation /><ReportedReviews /></div> : null}
          {section === 'billing' ? <AdminBilling /> : null}
          {section === 'providers' ? <><p className="panel-muted">Provider keys are configured server-side and are never displayed. Circuit state and model availability are live.</p><ProviderManagement /></> : null}
          {section === 'operations' ? <OpsPanel canWrite /> : null}
          {section === 'models' ? <SaModels confirm={setPending} /> : null}
          {section === 'support' ? <SaSupport confirm={setPending} selfId={me.id} /> : null}
          {section === 'content' ? <SaContentManager confirm={setPending} /> : null}
          {section === 'settings' ? <SaSettings confirm={setPending} /> : null}
          {section === 'audit' ? <SaAudit /> : null}
          {section === 'inbox' ? <SaInbox /> : null}
        </main>
      </div>
      <ConfirmDialog request={pending} onClose={() => setPending(null)} />
    </div>
  );
}
