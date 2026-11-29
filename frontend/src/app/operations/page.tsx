import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { UncertainOperationsPanel } from '@/components/platform/uncertain-operations';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <UncertainOperationsPanel />
    </PageFrame>
  );
}
