import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { MarketplacePanel } from '@/components/platform/marketplace-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <MarketplacePanel />
    </PageFrame>
  );
}
