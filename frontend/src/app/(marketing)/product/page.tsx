import type { Metadata } from 'next';
import Link from 'next/link';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';
import { DIFFERENTIATORS, PRODUCTS } from '@/lib/marketing/content';

export const metadata: Metadata = { title: 'Product', description: 'Agents, orchestration, goals, coding, research, browser automation, workflows, memory, knowledge, sandbox and marketplace.' };

export default function ProductPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Product" title="One platform for agentic work" lead="Every capability shares the same identity, permissions, quotas, approvals and audit trail — so adding a feature never adds a security gap." />
      <section className="mk-section"><div className="mk-container mk-grid mk-grid-3">
        {PRODUCTS.map((p) => (
          <Link key={p.slug} href={`/product/${p.slug}`} className="mk-card mk-card-link">
            <h2 className="mk-h3">{p.name}</h2><p className="mk-muted">{p.summary}</p><span className="mk-more">Details →</span>
          </Link>
        ))}
      </div></section>
      <section className="mk-section mk-section-alt"><div className="mk-container">
        <h2 className="mk-h2">How it compares</h2>
        <div className="mk-table-wrap"><table className="mk-table">
          <thead><tr><th scope="col">Capability</th><th scope="col">AI Agent Platform</th><th scope="col">Typical chat assistant</th></tr></thead>
          <tbody>
            <tr><th scope="row">Multiple specialised agents with tool allow-lists</th><td>Yes</td><td>Usually one general assistant</td></tr>
            <tr><th scope="row">Approval gates for risky actions</th><td>Per tool, per step</td><td>Rare</td></tr>
            <tr><th scope="row">Confined code sandbox</th><td>Unprivileged, seccomp + AppArmor</td><td>Varies</td></tr>
            <tr><th scope="row">Autonomous goals with evidence</th><td>Yes</td><td>Limited</td></tr>
            <tr><th scope="row">Multi-provider routing and fallback</th><td>Yes</td><td>Single vendor</td></tr>
            <tr><th scope="row">Append-only audit log and quotas</th><td>Yes</td><td>Enterprise tiers only</td></tr>
            <tr><th scope="row">Self-hostable</th><td>Docker Compose deployment</td><td>Usually SaaS only</td></tr>
          </tbody>
        </table></div>
        <div className="mk-grid mk-grid-4">{DIFFERENTIATORS.map((d) => <article className="mk-card" key={d.title}><h3 className="mk-h3">{d.title}</h3><p className="mk-muted">{d.copy}</p></article>)}</div>
      </div></section>
    </>
  );
}
