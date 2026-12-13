import type { Metadata } from 'next';
import type { ReactElement } from 'react';

import { ManagedChangelog } from '@/components/marketing/managed-content';
import { PageHero } from '@/components/marketing/site-chrome';
import { CHANGELOG } from '@/lib/marketing/content';

export const metadata: Metadata = { title: 'Changelog', description: 'What changed in AI Agent Platform.' };

export default function ChangelogPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Changelog" title="What’s new" lead="Release notes, newest first." />
      <section className="mk-section"><div className="mk-container mk-narrow">
        <ol className="mk-timeline"><ManagedChangelog />{CHANGELOG.map((c) => <li key={c.title}><h2 className="mk-h3">{c.title}</h2><ul className="mk-list">{c.items.map((i) => <li key={i}>{i}</li>)}</ul></li>)}</ol>
      </div></section>
    </>
  );
}
