import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { CodeWorkspace } from '@/components/platform/code-workspace';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <CodeWorkspace />
    </PageFrame>
  );
}
