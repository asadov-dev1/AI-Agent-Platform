'use client';

import type { ReactElement } from 'react';

import { BillingView } from '@/components/platform/billing-view';
import { PanelPage } from '@/components/ui/panel';

/** Personal billing: plan, usage, invoices. Organization billing is a tab of the organization page. */
export function BillingPanel(): ReactElement {
  return (
    <PanelPage title="Billing" description="Your plan, usage against its limits, invoices and payment history.">
      <BillingView canManage />
    </PanelPage>
  );
}
