import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { BrowserPanel } from '@/components/platform/browser-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <BrowserPanel />
    </PageFrame>
  );
}
