'use client';

import type { ReactElement } from 'react';

import { DeveloperMarketplace } from '@/components/platform/developer-marketplace';
import { PanelPage } from '@/components/ui/panel';

/** Top-level marketplace: browse, install (with explicit capability consent) and manage installs. */
export function MarketplacePanel(): ReactElement {
  return (
    <PanelPage title="Marketplace"
      description="Agents, tools, workflow templates and integrations from verified and community publishers. Every install asks you to grant exactly the capabilities it declares.">
      <DeveloperMarketplace />
    </PanelPage>
  );
}
