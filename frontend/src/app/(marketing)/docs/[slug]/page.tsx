import type { Metadata } from 'next';
import Link from 'next/link';
import type { ReactElement } from 'react';

import { ManagedDocPage } from '@/components/marketing/managed-content';
import { PageHero } from '@/components/marketing/site-chrome';
import { DOCS } from '@/lib/marketing/content';

export function generateStaticParams() {
  return DOCS.map((d) => ({ slug: d.slug }));
}

export async function generateMetadata({ params }: { params: Promise<{ slug: string }> }): Promise<Metadata> {
  const key = (await params).slug;
  const doc = DOCS.find((d) => d.slug === key);
  return doc ? { title: doc.title, description: doc.summary } : { title: 'Documentation' };
}

export default async function DocDetail({ params }: { params: Promise<{ slug: string }> }): Promise<ReactElement> {
  const { slug } = await params;
  const doc = DOCS.find((d) => d.slug === slug);
  // Not a built-in guide: a page published from the control center (or a 404 message).
  if (!doc) return <ManagedDocPage slug={slug} />;
  return (
    <>
      <PageHero eyebrow="Documentation" title={doc.title} lead={doc.summary} />
      <section className="mk-section"><div className="mk-container mk-docs">
        <nav aria-label="Documentation" className="mk-docs-nav">
          <ul>{DOCS.map((d) => <li key={d.slug}><Link href={`/docs/${d.slug}`} aria-current={d.slug === slug ? 'page' : undefined}>{d.title}</Link></li>)}</ul>
        </nav>
        <article className="mk-prose">
          {doc.sections.map((s) => <section key={s.heading}><h2 className="mk-h3">{s.heading}</h2>{s.body.map((b) => <p key={b}>{b}</p>)}</section>)}
        </article>
      </div></section>
    </>
  );
}
