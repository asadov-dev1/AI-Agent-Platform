import type { Metadata } from 'next';
import type { ReactElement } from 'react';

import { PricingTable } from '@/components/marketing/pricing-table';
import { PageHero } from '@/components/marketing/site-chrome';

export const metadata: Metadata = { title: 'Pricing', description: 'Plans and limits for AI Agent Platform, from the live billing configuration.' };

export default function PricingPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Pricing" title="Simple plans, enforced limits" lead="Plans and prices below come directly from the platform’s billing configuration. Usage is metered and limits are enforced on the server." />
      <section className="mk-section"><div className="mk-container"><PricingTable /></div></section>
    </>
  );
}
