import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { WorkspacesPanel } from '@/components/platform/workspaces-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <WorkspacesPanel />
    </PageFrame>
  );
}
