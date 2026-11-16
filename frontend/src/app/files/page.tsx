import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { FilesPanel } from '@/components/platform/files-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <FilesPanel />
    </PageFrame>
  );
}
