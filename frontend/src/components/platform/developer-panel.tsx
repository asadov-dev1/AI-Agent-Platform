'use client';

import Link from 'next/link';
import { useState, type ReactElement } from 'react';

import { DeveloperDocs } from '@/components/platform/developer-docs';
import { DeveloperKeys } from '@/components/platform/developer-keys';
import { DeveloperPublisher } from '@/components/platform/developer-publisher';
import { DeveloperUsage } from '@/components/platform/developer-usage';
import { DeveloperTeam } from '@/components/platform/developer-team';
import { DeveloperWebhooks } from '@/components/platform/developer-webhooks';
import { PanelPage, tabListKeys } from '@/components/ui/panel';
import { getMe } from '@/lib/api/platform';
import { useLoader } from '@/lib/use-loader';

const TABS = [
  { id: 'docs', label: 'Docs & SDKs' },
  { id: 'keys', label: 'API keys' },
  { id: 'webhooks', label: 'Webhooks' },
  { id: 'usage', label: 'Usage' },
  { id: 'publish', label: 'Publish' },
  { id: 'team', label: 'Team' },
] as const;
type Tab = (typeof TABS)[number]['id'];

export function DeveloperPanel(): ReactElement {
  const [tab, setTab] = useState<Tab>('docs');
  const me = useLoader((r) => getMe(r));
  return (
    <PanelPage
      title="Developer"
      description="Build on the platform: API keys with scoped access, SDKs, a CLI, an MCP server and signed webhooks."
      actions={<Link href="/marketplace" className="button-secondary panel-button-sm">Open marketplace</Link>}
    >
      <div role="tablist" onKeyDown={tabListKeys} aria-label="Developer sections" className="panel-row">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" id={`dev-tab-${t.id}`} aria-selected={tab === t.id} aria-controls="dev-tabpanel"
            className={tab === t.id ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} onClick={() => setTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id="dev-tabpanel" aria-labelledby={`dev-tab-${tab}`}>
        {tab === 'docs' ? <DeveloperDocs /> : null}
        {tab === 'keys' ? <DeveloperKeys /> : null}
        {tab === 'webhooks' ? <DeveloperWebhooks /> : null}
        {tab === 'usage' ? <DeveloperUsage /> : null}
        {tab === 'team' ? <DeveloperTeam /> : null}
        {tab === 'publish' ? <DeveloperPublisher isAdmin={me.data?.role === 'admin'} /> : null}
      </div>
    </PanelPage>
  );
}
