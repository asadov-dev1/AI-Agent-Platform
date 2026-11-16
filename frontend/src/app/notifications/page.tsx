import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { NotificationsPanel } from '@/components/platform/notifications-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <NotificationsPanel />
    </PageFrame>
  );
}
