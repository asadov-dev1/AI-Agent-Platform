import type { Metadata } from 'next';
import Link from 'next/link';
import type { ReactElement } from 'react';

import { ManagedDocsGrid } from '@/components/marketing/managed-content';
import { PageHero } from '@/components/marketing/site-chrome';
import { DOCS, INSTALL_GUIDES } from '@/lib/marketing/content';

export const metadata: Metadata = { title: 'Documentation', description: 'Guides, tutorials and reference for AI Agent Platform.' };

export default function DocsPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Documentation" title="Learn the platform" lead="Guides for users, administrators and developers." />
      <section className="mk-section"><div className="mk-container">
        <h2 className="mk-h2">Guides</h2>
        <div className="mk-grid mk-grid-3">{DOCS.map((d) => <Link key={d.slug} href={`/docs/${d.slug}`} className="mk-card mk-card-link"><h3 className="mk-h3">{d.title}</h3><p className="mk-muted">{d.summary}</p></Link>)}</div>
        <ManagedDocsGrid exclude={DOCS.map((d) => d.slug)} />
        <h2 className="mk-h2">Installation</h2>
        <div className="mk-grid mk-grid-3">{INSTALL_GUIDES.map((g) => <Link key={g.slug} href={`/install/${g.slug}`} className="mk-card mk-card-link"><h3 className="mk-h3">{g.name}</h3></Link>)}</div>
        <p className="mk-muted">Looking for answers? See the <Link href="/faq">FAQ</Link> or <Link href="/contact?kind=support">contact support</Link>.</p>
      </div></section>
    </>
  );
}
