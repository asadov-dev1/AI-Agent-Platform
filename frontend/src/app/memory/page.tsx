import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { MemoryPanel } from '@/components/platform/memory-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <MemoryPanel />
    </PageFrame>
  );
}
