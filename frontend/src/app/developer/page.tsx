import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { DeveloperPanel } from '@/components/platform/developer-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <DeveloperPanel />
    </PageFrame>
  );
}
