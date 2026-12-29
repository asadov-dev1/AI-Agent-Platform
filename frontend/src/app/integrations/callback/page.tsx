import type { ReactElement } from 'react';

import { PageFrame } from '@/components/layout/page-frame';
import { IntegrationOAuthCallback } from '@/components/platform/integration-oauth-callback';

export const dynamic = 'force-dynamic';

export default function Page(): ReactElement {
  return (
    <PageFrame>
      <IntegrationOAuthCallback />
    </PageFrame>
  );
}
