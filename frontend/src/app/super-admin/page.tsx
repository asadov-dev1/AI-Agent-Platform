import type { Metadata } from 'next';
import type { ReactElement } from 'react';

import { SuperAdminConsole } from '@/components/super-admin/super-admin-console';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Super Admin Control Center', robots: { index: false, follow: false } };

export default function SuperAdminPage(): ReactElement {
  return <SuperAdminConsole />;
}
