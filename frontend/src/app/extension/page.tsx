import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { ExtensionPanel } from '@/components/platform/extension-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <ExtensionPanel />
    </PageFrame>
  );
}
