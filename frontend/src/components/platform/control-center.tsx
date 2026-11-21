'use client';

import { useState, type ReactElement } from 'react';

import { PanelPage, tabListKeys } from '@/components/ui/panel';
import { AutonomousProjectsSection } from '@/components/platform/autonomy-projects';
import { EvidenceSection } from '@/components/platform/autonomy-evidence';
import { InsightsSection } from '@/components/platform/autonomy-insights';
import { PerformanceSection } from '@/components/platform/autonomy-performance';

type Tab = 'projects' | 'insights' | 'evidence' | 'performance';
const TABS: { id: Tab; label: string }[] = [
  { id: 'projects', label: 'Projects' },
  { id: 'insights', label: 'Attention' },
  { id: 'evidence', label: 'Activity & evidence' },
  { id: 'performance', label: 'Performance' },
];

export function ControlCenter(): ReactElement {
  const [tab, setTab] = useState<Tab>('projects');
  return (
    <PanelPage
      title="Control center"
      description="Long-running autonomous projects, what needs your attention, the evidence and reviews behind every result, and how your agents and models actually perform."
    >
      <div role="tablist" onKeyDown={tabListKeys} aria-label="Control center sections" className="panel-row">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" id={`cc-tab-${t.id}`} aria-selected={tab === t.id} aria-controls={`cc-panel-${t.id}`}
            className={tab === t.id ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} onClick={() => setTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`cc-panel-${tab}`} aria-labelledby={`cc-tab-${tab}`}>
        {tab === 'projects' ? <AutonomousProjectsSection /> : null}
        {tab === 'insights' ? <InsightsSection /> : null}
        {tab === 'evidence' ? <EvidenceSection /> : null}
        {tab === 'performance' ? <PerformanceSection /> : null}
      </div>
    </PanelPage>
  );
}
