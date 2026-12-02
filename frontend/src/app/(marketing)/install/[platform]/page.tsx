import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';
import { AVAILABILITY_LABEL, INSTALL_GUIDES } from '@/lib/marketing/content';

export function generateStaticParams() {
  return INSTALL_GUIDES.map((g) => ({ platform: g.slug }));
}

export async function generateMetadata({ params }: { params: Promise<{ platform: string }> }): Promise<Metadata> {
  const key = (await params).platform;
  const guide = INSTALL_GUIDES.find((g) => g.slug === key);
  return guide ? { title: `Install: ${guide.name}`, description: guide.status } : {};
}

export default async function InstallGuidePage({ params }: { params: Promise<{ platform: string }> }): Promise<ReactElement> {
  const { platform } = await params;
  const g = INSTALL_GUIDES.find((x) => x.slug === platform);
  if (!g) notFound();
  return (
    <>
      <PageHero eyebrow="Installation center" title={g.name} lead={g.status}>
        <span className={`mk-status mk-status-${g.availability}`}>{AVAILABILITY_LABEL[g.availability]}</span>
      </PageHero>
      <section className="mk-section"><div className="mk-container mk-docs">
        <nav aria-label="Platforms" className="mk-docs-nav"><ul>{INSTALL_GUIDES.map((x) => <li key={x.slug}><Link href={`/install/${x.slug}`} aria-current={x.slug === platform ? 'page' : undefined}>{x.name}</Link></li>)}</ul></nav>
        <article className="mk-prose">
          <h2 className="mk-h3">Prerequisites</h2>
          <ul className="mk-list">{g.prerequisites.map((p) => <li key={p}>{p}</li>)}</ul>
          <h2 className="mk-h3">Steps</h2>
          <ol className="mk-steps">{g.steps.map((s) => (
            <li key={s.title}><strong>{s.title}</strong>{s.detail ? <p>{s.detail}</p> : null}{s.code ? <pre className="mk-code"><code>{s.code}</code></pre> : null}</li>
          ))}</ol>
          <h2 className="mk-h3">First launch</h2>
          <ul className="mk-list">{g.firstLaunch.map((p) => <li key={p}>{p}</li>)}</ul>
          <h2 className="mk-h3">Updates</h2>
          <p>{g.updates}</p>
          <h2 className="mk-h3">Troubleshooting</h2>
          <dl className="mk-dl">{g.troubleshooting.map((t) => <div key={t.problem}><dt>{t.problem}</dt><dd>{t.fix}</dd></div>)}</dl>
        </article>
      </div></section>
    </>
  );
}
