import type { Metadata } from 'next';
import type { ReactElement } from 'react';

import { DemoExplorer } from '@/components/marketing/demo-explorer';
import { PageHero } from '@/components/marketing/site-chrome';

export const metadata: Metadata = { title: 'Interactive demo', description: 'Explore the AI Agent Platform interface with sample data — no account needed.' };

export default function DemoPage(): ReactElement {
  return (
    <>
      <PageHero eyebrow="Interactive demo" title="Explore the workspace" lead="A sandboxed demo with sample projects, agents, conversations and workflows. Nothing here touches real accounts, models, tools or payments — simulated results are always labelled." />
      <section className="mk-section"><div className="mk-container"><DemoExplorer /></div></section>
    </>
  );
}
