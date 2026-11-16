import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { GoalsPanel } from '@/components/platform/goals-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <GoalsPanel />
    </PageFrame>
  );
}
