import type { Metadata } from 'next';
import { Suspense, type ReactElement } from 'react';

import { ContactForm } from '@/components/marketing/contact-form';
import { PageHero } from '@/components/marketing/site-chrome';

export const metadata: Metadata = { title: 'Contact & support', description: 'Contact sales, get support, report a security issue or send feedback.' };

export default function ContactPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Contact" title="Talk to us" lead="Sales, support, security reports and product feedback all reach the platform team’s inbox." />
      <section className="mk-section"><div className="mk-container mk-narrow"><Suspense fallback={null}><ContactForm /></Suspense></div></section>
    </>
  );
}
