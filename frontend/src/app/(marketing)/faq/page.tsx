import type { Metadata } from 'next';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';
import { FAQ } from '@/lib/marketing/content';

export const metadata: Metadata = { title: 'FAQ', description: 'Frequently asked questions about AI Agent Platform.' };

export default function FaqPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="FAQ" title="Frequently asked questions" lead="Short, accurate answers. Can’t find yours? Contact support." />
      <section className="mk-section"><div className="mk-container mk-narrow">
        {FAQ.map((f) => <details key={f.q} className="mk-faq"><summary>{f.q}</summary><p>{f.a}</p></details>)}
      </div></section>
    </>
  );
}
