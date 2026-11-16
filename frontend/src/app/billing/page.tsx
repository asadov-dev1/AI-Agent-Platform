import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { BillingPanel } from '@/components/platform/billing-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <BillingPanel />
    </PageFrame>
  );
}
