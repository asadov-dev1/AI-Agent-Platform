import type { Metadata } from 'next';
import Link from 'next/link';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';

export const metadata: Metadata = { title: 'Enterprise', description: 'Organizations, SSO, policies, quotas, audit and self-hosted deployment.' };

const FEATURES = [
  ['Organizations', 'Members, roles (owner, admin, developer, member, viewer), invitations and shared workspaces, agents and workflows.'],
  ['Single sign-on', 'OIDC SSO per organization with domain restrictions and a default role.'],
  ['Policies', 'Require MFA, cap session age, and choose open or allow-listed agent and integration policies.'],
  ['Quotas and billing', 'Organization plans and seat limits, usage metering, invoices and Stripe-backed payments.'],
  ['Audit', 'Organization audit trail plus a platform-wide, append-only log with integrity seals.'],
  ['Deployment', 'Docker Compose deployment with health checks, private networks, non-root containers and documented runbooks.'],
];

export default function EnterprisePage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Enterprise" title="Agentic AI your security team can approve" lead="Governance, isolation and observability for organizations rolling out AI agents.">
        <div className="mk-actions"><Link className="mk-btn mk-btn-primary" href="/contact?kind=sales">Talk to us</Link><Link className="mk-btn mk-btn-ghost" href="/security">Security overview</Link></div>
      </PageHero>
      <section className="mk-section"><div className="mk-container mk-grid mk-grid-3">
        {FEATURES.map(([t, c]) => <article key={t} className="mk-card"><h2 className="mk-h3">{t}</h2><p className="mk-muted">{c}</p></article>)}
      </div></section>
    </>
  );
}
