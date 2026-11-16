import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { TestCheckout } from '@/components/platform/billing-test-checkout';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <TestCheckout />
    </PageFrame>
  );
}
