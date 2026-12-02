import type { Metadata } from 'next';
import type { ReactElement } from 'react';

import { PageHero } from '@/components/marketing/site-chrome';

export const metadata: Metadata = { title: 'Privacy & data handling', description: 'What data AI Agent Platform stores, why, and how you control it.' };

const SECTIONS = [
  { h: 'What we store', p: ['Account data: username, password hash (Argon2id), role, MFA secrets (encrypted), sessions and devices.', 'Content you create: conversations, files, memories, workflows, goals and their execution records.', 'Operational data: usage and cost metering, audit events (actions, not content), request IDs.'] },
  { h: 'How content reaches AI models', p: ['Prompts and the context needed to answer them are sent to the model providers your operator configured. Provider API keys stay on the server and are never shown to users or administrators.'] },
  { h: 'Who can see your data', p: ['You, and members of workspaces, projects or organizations you share with. Isolation is enforced on the server.', 'Platform administrators can see account metadata and usage needed to operate the service. Administrative actions are audited; passwords, API keys and provider secrets are never revealed.'] },
  { h: 'Your controls', p: ['Delete conversations, files and memories at any time. Review and edit stored memories and memory privacy settings.', 'Revoke sessions, devices, API keys and the browser extension.', 'Request account deletion via support. Deletion is first reversible (soft) for safety, then completed.'] },
  { h: 'Public demo', p: ['The interactive demo uses fixed sample data. What you type is not stored and is not sent to any AI model.'] },
  { h: 'Contact form', p: ['Messages you send through the contact form are stored for the support team to answer and are not used for anything else.'] },
];

export default function PrivacyPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Privacy" title="Privacy and data handling" lead="A plain-language description of the data the platform processes. Your operator’s own legal terms apply to their deployment." />
      <section className="mk-section"><div className="mk-container mk-narrow">
        {SECTIONS.map((s) => <section key={s.h} className="mk-prose"><h2 className="mk-h3">{s.h}</h2>{s.p.map((t) => <p key={t}>{t}</p>)}</section>)}
      </div></section>
    </>
  );
}
