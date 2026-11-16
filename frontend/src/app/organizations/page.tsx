import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { OrganizationPanel } from '@/components/platform/organization-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <OrganizationPanel />
    </PageFrame>
  );
}
