import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { IntegrationsPanel } from '@/components/platform/integrations-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <IntegrationsPanel />
    </PageFrame>
  );
}
