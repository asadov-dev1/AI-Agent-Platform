import Link from 'next/link';
import type { ReactElement } from 'react';

const STEPS: { href: string; title: string; copy: string }[] = [
  { href: '/workspaces', title: 'Create a workspace and project', copy: 'Projects hold files, knowledge retrieval, shared memory and default agent/model settings.' },
  { href: '/files', title: 'Upload files', copy: 'Documents are inspected, extracted and indexed for the project’s knowledge search.' },
  { href: '/agents', title: 'Build or choose agents', copy: 'Specialised built-in agents, or your own with an explicit list of permitted tools.' },
  { href: '/goals', title: 'Run a goal', copy: 'Multi-step Goal Runs with plan review, budgets, critic checks and resume.' },
  { href: '/workflows', title: 'Automate with workflows', copy: 'Scheduled or webhook-triggered multi-step automations.' },
  { href: '/research', title: 'Deep research', copy: 'Cited research reports with source verification.' },
  { href: '/code', title: 'Coding workspace & sandbox', copy: 'Code tasks executed in an isolated sandbox container.' },
  { href: '/browser', title: 'Browser automation', copy: 'Supervised browser sessions with approvals for risky actions.' },
  { href: '/memory', title: 'Memory', copy: 'What the assistant remembers about you, editable and deletable.' },
  { href: '/marketplace', title: 'Marketplace', copy: 'Install reviewed agents, tools and workflow templates.' },
  { href: '/settings', title: 'AI providers & models', copy: 'Your default model, fallback chain and account security.' },
  { href: '/developer', title: 'Developer tools', copy: 'API keys, webhooks, SDKs, MCP and the terminal coding agent (aiagent code).' },
];

/** First-run guide shown in Chat when no conversation is open. Every entry
 * links to a real page; nothing here is simulated. */
export function GetStarted(): ReactElement {
  return (
    <section className="get-started" aria-labelledby="get-started-title">
      <h2 id="get-started-title" className="message-empty-title">Get started</h2>
      <p className="message-empty-copy">Start a new chat on the left, or explore what the platform can do:</p>
      <ul className="get-started-grid">
        {STEPS.map((s) => (
          <li key={s.href}><Link href={s.href} className="get-started-card"><strong>{s.title}</strong><span>{s.copy}</span></Link></li>
        ))}
      </ul>
    </section>
  );
}
