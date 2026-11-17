import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { ProactivePanel } from '@/components/platform/proactive-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <ProactivePanel />
    </PageFrame>
  );
}
