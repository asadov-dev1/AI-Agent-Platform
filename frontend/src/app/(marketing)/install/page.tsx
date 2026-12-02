import type { Metadata } from 'next';
import Link from 'next/link';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';
import { AVAILABILITY_LABEL, INSTALL_GUIDES } from '@/lib/marketing/content';

export const metadata: Metadata = { title: 'Installation center', description: 'Install AI Agent Platform on the web, as a PWA, on desktop, mobile, the browser extension and developer tools.' };

export default function InstallPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Installation center" title="Use the platform wherever you work" lead="Every guide states its real availability. “Build from source” means no prebuilt, signed installer has been published yet." />
      <section className="mk-section"><div className="mk-container mk-grid mk-grid-3">
        {INSTALL_GUIDES.map((g) => (
          <Link key={g.slug} href={`/install/${g.slug}`} className="mk-card mk-card-link">
            <span className={`mk-status mk-status-${g.availability}`}>{AVAILABILITY_LABEL[g.availability]}</span>
            <h2 className="mk-h3">{g.name}</h2>
            <p className="mk-muted">{g.status}</p>
          </Link>
        ))}
      </div></section>
    </>
  );
}
