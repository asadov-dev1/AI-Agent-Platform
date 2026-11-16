import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { AgentsPageBody } from '@/components/platform/page-bodies';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <AgentsPageBody />
    </PageFrame>
  );
}
