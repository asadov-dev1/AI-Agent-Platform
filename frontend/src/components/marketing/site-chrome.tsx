import Link from 'next/link';
import type { ReactElement } from 'react';

import { AnnouncementBar } from '@/components/marketing/announcement-bar';

const NAV = [
  { href: '/product', label: 'Product' },
  { href: '/use-cases', label: 'Use cases' },
  { href: '/pricing', label: 'Pricing' },
  { href: '/docs', label: 'Docs' },
  { href: '/install', label: 'Install' },
  { href: '/security', label: 'Security' },
  { href: '/demo', label: 'Demo' },
];

export function SiteHeader(): ReactElement {
  return (
    <header className="mk-header">
      <AnnouncementBar />
      <nav className="mk-nav mk-container" aria-label="Main navigation">
        <Link className="mk-brand" href="/" aria-label="AI Agent Platform home">
          <span className="brand-mark" aria-hidden="true">AI</span>
          <span>AI Agent Platform</span>
        </Link>
        <ul className="mk-nav-links">
          {NAV.map((item) => <li key={item.href}><Link href={item.href}>{item.label}</Link></li>)}
        </ul>
        <div className="mk-nav-actions">
          <Link className="mk-link" href="/login">Sign in</Link>
          <Link className="mk-btn mk-btn-primary" href="/register">Get started</Link>
        </div>
        <details className="mk-mobile">
          <summary className="mk-btn mk-btn-ghost" aria-label="Open menu">Menu</summary>
          <div className="mk-mobile-panel">
            {NAV.map((item) => <Link key={item.href} href={item.href}>{item.label}</Link>)}
            <Link href="/login">Sign in</Link>
            <Link className="mk-btn mk-btn-primary" href="/register">Get started</Link>
          </div>
        </details>
      </nav>
    </header>
  );
}

const FOOTER = [
  { title: 'Product', links: [['/product', 'Overview'], ['/product/agents', 'Agents'], ['/product/orchestration', 'Orchestration'], ['/product/marketplace', 'Marketplace'], ['/pricing', 'Pricing'], ['/demo', 'Demo']] },
  { title: 'Resources', links: [['/docs', 'Documentation'], ['/docs/getting-started', 'Getting started'], ['/install', 'Install'], ['/faq', 'FAQ'], ['/changelog', 'Changelog']] },
  { title: 'Company', links: [['/enterprise', 'Enterprise'], ['/security', 'Security'], ['/privacy', 'Privacy & data'], ['/contact', 'Contact & support']] },
];

export function SiteFooter(): ReactElement {
  return (
    <footer className="mk-footer">
      <div className="mk-container mk-footer-grid">
        <div>
          <Link className="mk-brand" href="/"><span className="brand-mark" aria-hidden="true">AI</span><span>AI Agent Platform</span></Link>
          <p className="mk-muted">Secure multi-agent work, from question to verified result.</p>
        </div>
        {FOOTER.map((col) => (
          <nav key={col.title} aria-label={col.title}>
            <h2 className="mk-footer-title">{col.title}</h2>
            <ul>{col.links.map(([href, label]) => <li key={href}><Link href={href}>{label}</Link></li>)}</ul>
          </nav>
        ))}
      </div>
      <div className="mk-container mk-footer-base mk-muted">© {new Date().getFullYear()} AI Agent Platform</div>
    </footer>
  );
}

export function PageHero({ eyebrow, title, lead, children }: { eyebrow: string; title: string; lead: string; children?: React.ReactNode }): ReactElement {
  return (
    <section className="mk-page-hero">
      <div className="mk-container">
        <p className="mk-eyebrow">{eyebrow}</p>
        <h1 className="mk-h1">{title}</h1>
        <p className="mk-lead">{lead}</p>
        {children}
      </div>
    </section>
  );
}
