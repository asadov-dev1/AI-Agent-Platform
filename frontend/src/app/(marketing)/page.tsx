import Link from 'next/link';
import type { ReactElement } from 'react';

import { ProductPreview } from '@/components/marketing/product-preview';
import { DIFFERENTIATORS, PRODUCTS, USE_CASES } from '@/lib/marketing/content';

const LIFECYCLE = ['Authenticate', 'Analyse task', 'Route agent + model', 'Plan', 'Execute approved tools', 'Validate & review', 'Persist, meter, audit'];

export default function HomePage(): ReactElement {
  return (
    <>
      <section className="mk-hero">
        <div className="mk-container mk-hero-grid">
          <div>
            <p className="mk-eyebrow">Secure AI agent platform</p>
            <h1 className="mk-display">Delegate real work to AI agents — and keep control of every step.</h1>
            <p className="mk-lead">
              Specialised agents, multi-agent orchestration, autonomous goals, research, coding and browser
              automation in one platform with approvals, sandboxing, quotas and a complete audit trail.
            </p>
            <div className="mk-actions">
              <Link className="mk-btn mk-btn-primary" href="/register">Get started</Link>
              <Link className="mk-btn mk-btn-ghost" href="/demo">Try the interactive demo</Link>
            </div>
            <p className="mk-muted mk-small">No account needed for the demo. It uses sample data and never runs real models or tools.</p>
          </div>
          <ProductPreview />
        </div>
      </section>

      <section className="mk-section" aria-labelledby="why">
        <div className="mk-container">
          <p className="mk-eyebrow">Why this platform</p>
          <h2 id="why" className="mk-h2">Built for work you can trust, not just demos.</h2>
          <div className="mk-grid mk-grid-4">
            {DIFFERENTIATORS.map((d) => (
              <article key={d.title} className="mk-card"><h3 className="mk-h3">{d.title}</h3><p className="mk-muted">{d.copy}</p></article>
            ))}
          </div>
        </div>
      </section>

      <section className="mk-section mk-section-alt" aria-labelledby="capabilities">
        <div className="mk-container">
          <p className="mk-eyebrow">Capabilities</p>
          <h2 id="capabilities" className="mk-h2">Everything an agent team needs, integrated.</h2>
          <div className="mk-grid mk-grid-3">
            {PRODUCTS.map((p) => (
              <Link key={p.slug} href={`/product/${p.slug}`} className="mk-card mk-card-link">
                <h3 className="mk-h3">{p.name}</h3>
                <p className="mk-muted">{p.summary}</p>
                <span className="mk-more">Learn more →</span>
              </Link>
            ))}
          </div>
        </div>
      </section>

      <section className="mk-section" aria-labelledby="architecture">
        <div className="mk-container">
          <p className="mk-eyebrow">Architecture</p>
          <h2 id="architecture" className="mk-h2">One controlled lifecycle for every request.</h2>
          <p className="mk-lead">Chat, workflows, goals, the API and the browser extension all pass through the same authenticated, metered and audited execution path.</p>
          <ol className="mk-lifecycle">
            {LIFECYCLE.map((step, i) => <li key={step}><span>{String(i + 1).padStart(2, '0')}</span>{step}</li>)}
          </ol>
        </div>
      </section>

      <section className="mk-section mk-section-alt" aria-labelledby="uses">
        <div className="mk-container">
          <p className="mk-eyebrow">Use cases</p>
          <h2 id="uses" className="mk-h2">What teams use it for.</h2>
          <div className="mk-grid mk-grid-3">
            {USE_CASES.slice(0, 3).map((u) => (
              <article key={u.title} className="mk-card"><h3 className="mk-h3">{u.title}</h3><p className="mk-muted">{u.copy}</p></article>
            ))}
          </div>
          <p><Link className="mk-more" href="/use-cases">All use cases →</Link></p>
        </div>
      </section>

      <section className="mk-section">
        <div className="mk-container mk-cta">
          <div>
            <h2 className="mk-h2">Start in the browser. Install anywhere.</h2>
            <p className="mk-muted">Web and installable web app today; desktop, Android, extension, SDKs, CLI and MCP from the same backend.</p>
          </div>
          <div className="mk-actions">
            <Link className="mk-btn mk-btn-primary" href="/register">Create an account</Link>
            <Link className="mk-btn mk-btn-ghost" href="/install">Installation center</Link>
          </div>
        </div>
      </section>
    </>
  );
}
