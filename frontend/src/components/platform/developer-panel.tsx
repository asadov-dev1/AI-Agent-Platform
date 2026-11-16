'use client';

import { useState, type ReactElement } from 'react';

import { DeveloperDocs } from '@/components/platform/developer-docs';
import { DeveloperKeys } from '@/components/platform/developer-keys';
import { DeveloperUsage } from '@/components/platform/developer-usage';
import { DeveloperWebhooks } from '@/components/platform/developer-webhooks';
import { PanelPage } from '@/components/ui/panel';

const TABS = [
  { id: 'docs', label: 'Docs & SDKs' },
  { id: 'keys', label: 'API keys' },
  { id: 'webhooks', label: 'Webhooks' },
  { id: 'usage', label: 'Usage' },
] as const;
type Tab = (typeof TABS)[number]['id'];

export function DeveloperPanel(): ReactElement {
  const [tab, setTab] = useState<Tab>('docs');
  return (
    <PanelPage
      title="Developer"
      description="Build on the platform: API keys with scoped access, SDKs, a CLI, an MCP server and signed webhooks."
    >
      <div role="tablist" aria-label="Developer sections" className="panel-row">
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
      </div>
    </PanelPage>
  );
}
