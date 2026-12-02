import type { Metadata } from 'next';
import Link from 'next/link';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';
import { USE_CASES } from '@/lib/marketing/content';

export const metadata: Metadata = { title: 'Use cases', description: 'How teams use AI Agent Platform for research, engineering, support, documents, data and long-running goals.' };

export default function UseCasesPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Use cases" title="Work that agents can actually finish" lead="Concrete patterns built from the platform’s real capabilities." />
      <section className="mk-section"><div className="mk-container mk-grid mk-grid-2">
        {USE_CASES.map((u) => (
          <article key={u.title} className="mk-card"><h2 className="mk-h3">{u.title}</h2><p className="mk-muted">{u.copy}</p><Link className="mk-more" href={`/product/${u.product}`}>Related capability →</Link></article>
        ))}
      </div></section>
    </>
  );
}
