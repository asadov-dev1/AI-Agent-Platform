import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { ExtensionConnect } from '@/components/platform/extension-connect';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <ExtensionConnect />
    </PageFrame>
  );
}
