import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { SettingsPanel } from '@/components/platform/settings-panel';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <SettingsPanel />
    </PageFrame>
  );
}
