import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { EvaluationsPageBody } from '@/components/platform/page-bodies';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <EvaluationsPageBody />
    </PageFrame>
  );
}
