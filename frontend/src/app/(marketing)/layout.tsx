import type { Metadata } from 'next';
import type { ReactElement, ReactNode } from 'react';

import { SiteFooter, SiteHeader } from '@/components/marketing/site-chrome';
import { SITE } from '@/lib/marketing/content';
import './marketing.css';

export const metadata: Metadata = {
  title: { default: `${SITE.name} — ${SITE.tagline}`, template: `%s · ${SITE.name}` },
  description: SITE.description,
  openGraph: { title: SITE.name, description: SITE.description, type: 'website' },
  twitter: { card: 'summary', title: SITE.name, description: SITE.description },
};

export default function MarketingLayout({ children }: { children: ReactNode }): ReactElement {
  return (
    <div className="mk-root">
      <a className="mk-skip" href="#main">Skip to content</a>
      <SiteHeader />
      <main id="main">{children}</main>
      <SiteFooter />
    </div>
  );
}
