'use client';

import type { ReactElement } from 'react';

import { OpsPanel } from '@/components/platform/ops-panel';

/** Super-admin operations section reuses the shared ops panel so health,
 * alerts and alert rules are rendered and authorized identically everywhere. */
export function SaHealth({ canWrite = true }: { canWrite?: boolean }): ReactElement {
  return <OpsPanel canWrite={canWrite} />;
}
