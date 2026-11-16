import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { ControlCenter } from '@/components/platform/control-center';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <ControlCenter />
    </PageFrame>
  );
}
