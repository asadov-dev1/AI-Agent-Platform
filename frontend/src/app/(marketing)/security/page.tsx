import type { Metadata } from 'next';
import Link from 'next/link';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';

export const metadata: Metadata = { title: 'Security', description: 'How AI Agent Platform protects accounts, data, tools and execution.' };

const AREAS = [
  { title: 'Identity and sessions', items: ['Argon2id password hashing', 'Short-lived access tokens; rotating refresh tokens with replay detection that revokes the whole session family', 'TOTP multi-factor authentication with recovery codes', 'Session and device revocation that takes effect immediately', 'Organization SSO, MFA requirements and session lifetime policies'] },
  { title: 'Authorization', items: ['Ownership enforced in repository queries — never trusted from the client', 'Role-based platform permissions; denials are audited', 'Scoped, expiring, rate-limited API keys that can never reach administrative endpoints', 'Separate super-administrator role for platform configuration'] },
  { title: 'AI and tool safety', items: ['Explicit per-agent tool allow-lists', 'Human approval for high-risk tools, browser actions and autonomous steps', 'External content fenced and treated as untrusted data (prompt-injection defence)', 'No eval: expressions are parsed safely', 'Execution, step and budget limits; timeouts and cancellation'] },
  { title: 'Sandboxed execution', items: ['Disposable containers, unprivileged user, zero capabilities, no-new-privileges', 'Seccomp profile and AppArmor enforcement on verified hosts', 'CPU, memory and time limits; orphan containers reaped automatically'] },
  { title: 'Platform hardening', items: ['Request size limits, rate limits, strict validation and safe error responses', 'Security headers and restricted CORS', 'Private database and Redis networks by default', 'Structured logs with request IDs that never contain passwords, tokens or keys'] },
  { title: 'Audit and accountability', items: ['Append-only audit log for security events and privileged actions with before/after values', 'Audit integrity seals for tamper evidence', 'Organization-level audit trails for tenant admins'] },
];

export default function SecurityPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Security" title="Security is the architecture, not a feature" lead="The controls below are implemented and enforced on the server. We describe limitations honestly rather than overstating guarantees." />
      <section className="mk-section"><div className="mk-container mk-grid mk-grid-2">
        {AREAS.map((a) => <article key={a.title} className="mk-card"><h2 className="mk-h3">{a.title}</h2><ul className="mk-list">{a.items.map((i) => <li key={i}>{i}</li>)}</ul></article>)}
      </div></section>
      <section className="mk-section mk-section-alt"><div className="mk-container mk-narrow">
        <h2 className="mk-h2">Responsible disclosure</h2>
        <p className="mk-muted">Found a vulnerability? Report it through the <Link href="/contact?kind=security">security contact form</Link>. Please do not test against other users’ data.</p>
        <h2 className="mk-h2">Known limitations</h2>
        <ul className="mk-list"><li>Sandbox AppArmor confinement is verified per host; a new host must repeat the verification.</li><li>Pattern-based secret redaction in the browser extension is best-effort, which is why every capture is previewed first.</li><li>No third-party certification (SOC 2, ISO 27001) is claimed.</li></ul>
      </div></section>
    </>
  );
}
