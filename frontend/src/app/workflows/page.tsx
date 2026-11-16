import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { WorkflowsPanel } from '@/components/platform/workflows-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <WorkflowsPanel />
    </PageFrame>
  );
}
