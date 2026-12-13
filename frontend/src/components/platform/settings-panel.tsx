'use client';

import Link from 'next/link';
import type { ReactElement } from 'react';

import { MediaPrivacy } from '@/components/chat/media-tools';
import { AccountSecurity } from '@/components/platform/account-security';
import { ProviderManagement } from '@/components/platform/provider-management';
import { SupportAccessConsent } from '@/components/platform/support-access-consent';
import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, ErrorNote, Loading, PanelPage, formatDate } from '@/components/ui/panel';
import { getMe } from '@/lib/api/platform';
import { useLoader } from '@/lib/use-loader';

/** Profile, account security (MFA, sessions) and privacy for the signed-in user. */
export function SettingsPanel(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const me = useLoader((r) => getMe(r));
  return (
    <PanelPage title="Settings" description="Your profile, AI providers and models, sign-in security, support access and privacy preferences.">
      <ErrorNote message={me.error} />
      <Card title="Profile">
        {me.loading && !me.data ? <Loading /> : null}
        {me.data ? (
          <dl className="settings-list">
            <dt>Username</dt><dd>{me.data.username}</dd>
            <dt>User ID</dt><dd><code className="panel-mono">{me.data.id}</code> <span className="panel-muted">— share this when someone adds you to a workspace or project</span></dd>
            <dt>Role</dt><dd><Badge value={me.data.role} /></dd>
            <dt>Member since</dt><dd>{formatDate(me.data.created_at)}</dd>
          </dl>
        ) : null}
      </Card>
      <ProviderManagement />
      <AccountSecurity />
      <SupportAccessConsent />
      <Card title="Privacy">
        <MediaPrivacy request={requestAuthenticated} />
        <p className="panel-muted">
          Memory contents and retention are managed on the <Link href="/memory">Memory</Link> page; notification delivery and quiet hours on <Link href="/proactive">Proactive</Link>.
        </p>
      </Card>
    </PanelPage>
  );
}
