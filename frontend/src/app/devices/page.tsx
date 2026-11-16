import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { DevicesPanel } from '@/components/platform/devices-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <DevicesPanel />
    </PageFrame>
  );
}
