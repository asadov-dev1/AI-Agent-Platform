import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { ApprovalsPanel } from '@/components/platform/approvals-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <ApprovalsPanel />
    </PageFrame>
  );
}
