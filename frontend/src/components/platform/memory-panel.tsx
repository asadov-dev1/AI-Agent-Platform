'use client';

import { useState, type ReactElement } from 'react';

import { PanelPage, tabListKeys } from '@/components/ui/panel';
import { getOverview } from '@/lib/api/memory';
import { useLoader } from '@/lib/use-loader';
import { KnowledgeGraph } from '@/components/platform/knowledge-graph';
import { MemoryLibrary } from '@/components/platform/memory-library';
import { MemoryPrivacy } from '@/components/platform/memory-privacy';
import { MemoryReview } from '@/components/platform/memory-review';

type Tab = 'library' | 'graph' | 'review' | 'privacy';

export function MemoryPanel(): ReactElement {
  const [tab, setTab] = useState<Tab>('library');
  const [focusEntity, setFocusEntity] = useState<number | null>(null);
  const overview = useLoader((r) => getOverview(r));

  const open = (value: Tab, label: string) => (
    <button key={value} type="button" role="tab" id={`memory-tab-${value}`} aria-selected={tab === value} aria-controls="memory-tabpanel"
      className={tab === value ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'} onClick={() => { if (value !== 'graph') setFocusEntity(null); setTab(value); }}>{label}</button>
  );
  const data = overview.data;

  return (
    <PanelPage
      title="Memory & Knowledge"
      description="What the platform remembers about you and your work, and how it connects. Agents recall what is relevant; you decide what is kept."
    >
      {data ? (
        <p className="panel-muted" role="status">
          {data.by_status.active ?? 0} active memories · {data.entities} entities · {data.relations} relationships
          {data.open_conflicts ? ` · ${data.open_conflicts} to review` : ''}
        </p>
      ) : null}
      <div role="tablist" onKeyDown={tabListKeys} aria-label="Memory views" className="panel-row">
        {open('library', 'Library')}
        {open('graph', 'Knowledge graph')}
        {open('review', data?.open_conflicts ? `Review (${data.open_conflicts})` : 'Review')}
        {open('privacy', 'Privacy & data')}
      </div>
      <div role="tabpanel" id="memory-tabpanel" aria-labelledby={`memory-tab-${tab}`}>
        {tab === 'library' ? <MemoryLibrary onChanged={() => void overview.reload()} onOpenEntity={(id) => { setFocusEntity(id); setTab('graph'); }} /> : null}
        {tab === 'graph' ? <KnowledgeGraph initialEntityId={focusEntity} /> : null}
        {tab === 'review' ? <MemoryReview onChanged={() => void overview.reload()} /> : null}
        {tab === 'privacy' ? <MemoryPrivacy onChanged={() => void overview.reload()} /> : null}
      </div>
    </PanelPage>
  );
}
