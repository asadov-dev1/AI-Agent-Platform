import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { ResearchPanel } from '@/components/platform/research-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <ResearchPanel />
    </PageFrame>
  );
}
