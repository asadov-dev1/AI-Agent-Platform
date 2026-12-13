'use client';

import Link from 'next/link';
import { useEffect, useState, type ReactElement } from 'react';

import { MessageContent } from '@/components/chat/message-content';
import { getPublishedContent, getPublishedPage, type PublishedContent, type PublishedPage } from '@/lib/api/public';

const dateOf = (iso: string) => new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' });

/** Documentation pages published from the Super Admin control center,
 * listed next to the built-in guides. Renders nothing when there are none
 * or the API is unreachable (the built-in guides remain). */
export function ManagedDocsGrid({ exclude }: { exclude: string[] }): ReactElement | null {
  const [docs, setDocs] = useState<PublishedContent[]>([]);
  useEffect(() => { void getPublishedContent('docs').then(setDocs).catch(() => undefined); }, []);
  const shown = docs.filter((d) => !exclude.includes(d.slug));
  if (shown.length === 0) return null;
  return (
    <>
      <h2 className="mk-h2">More guides</h2>
      <div className="mk-grid mk-grid-3">{shown.map((d) => <Link key={d.slug} href={`/docs/${d.slug}`} className="mk-card mk-card-link"><h3 className="mk-h3">{d.title}</h3><p className="mk-muted">{d.summary}</p></Link>)}</div>
    </>
  );
}

export function ManagedDocPage({ slug }: { slug: string }): ReactElement {
  const [page, setPage] = useState<PublishedPage | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'missing'>('loading');
  useEffect(() => {
    void getPublishedPage('docs', slug).then((p) => { setPage(p); setState('ready'); }).catch(() => setState('missing'));
  }, [slug]);
  if (state === 'loading') return <section className="mk-section"><div className="mk-container mk-narrow"><p className="mk-muted" role="status">Loading…</p></div></section>;
  if (state === 'missing' || !page) {
    return <section className="mk-section"><div className="mk-container mk-narrow"><h1 className="mk-h2">Page not found</h1><p className="mk-muted">This guide does not exist or is no longer published. <Link href="/docs">Back to documentation</Link>.</p></div></section>;
  }
  return (
    <section className="mk-section"><div className="mk-container mk-narrow">
      <p className="mk-eyebrow">Documentation</p>
      <h1 className="mk-h2">{page.title}</h1>
      {page.summary ? <p className="mk-muted">{page.summary}</p> : null}
      <article className="mk-prose"><MessageContent text={page.body} /></article>
      <p className="mk-muted">Updated {dateOf(page.published_at)} · <Link href="/docs">All documentation</Link></p>
    </div></section>
  );
}

/** Changelog entries published from the control center, newest first,
 * shown above the built-in release notes. */
export function ManagedChangelog(): ReactElement | null {
  const [entries, setEntries] = useState<(PublishedContent & { body?: string })[]>([]);
  useEffect(() => { void getPublishedContent('changelog').then(setEntries).catch(() => undefined); }, []);
  if (entries.length === 0) return null;
  return (
    <>{entries.map((e) => (
      <li key={e.slug}>
        <h2 className="mk-h3">{e.title}</h2>
        <p className="mk-muted">{dateOf(e.published_at)}{e.summary ? ` — ${e.summary}` : ''}</p>
        {e.body ? <MessageContent text={e.body} /> : null}
      </li>
    ))}</>
  );
}
