'use client';

import { useState, type ReactElement } from 'react';

import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import { getInsights } from '@/lib/api/autonomy';
import { listProjects } from '@/lib/api/workspaces';
import { useLoader } from '@/lib/use-loader';
import type { Insight } from '@/types/autonomy';

const KIND_LABEL: Record<Insight['kind'], string> = {
  blocker: 'Blocker', missing_requirement: 'Missing requirement', risk: 'Risk', next_action: 'Next action',
};

export function InsightList({ items }: { items: Insight[] }): ReactElement {
  if (items.length === 0) return <Empty>Nothing needs your attention right now.</Empty>;
  return (
    <ul className="panel-stack" aria-label="Insights">
      {items.map((i, index) => (
        <li key={`${i.resource_type}-${i.resource_id}-${index}`} className="panel-stack panel-card">
          <div className="panel-row"><Badge value={i.severity} /><strong>{i.title}</strong><span className="panel-muted">{KIND_LABEL[i.kind]}</span></div>
          <span>{i.detail}</span>
          {i.action ? <span className="panel-muted">Suggested: {i.action.label}</span> : null}
        </li>
      ))}
    </ul>
  );
}

export function InsightsSection(): ReactElement {
  const [projectId, setProjectId] = useState('');
  const projects = useLoader((req) => listProjects(req, { limit: 100 }));
  const insights = useLoader((req) => getInsights(req, projectId ? Number(projectId) : undefined), [projectId], 10000);
  return (
    <Card title="Proactive assistance">
      <div className="panel-stack">
        <label className="field-label" htmlFor="insight-project">Scope</label>
        <select id="insight-project" className="field-control" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
          <option value="">All my work</option>
          {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <ErrorNote message={insights.error} />
        {insights.loading && !insights.data ? <Loading /> : null}
        {insights.data ? <InsightList items={insights.data} /> : null}
      </div>
    </Card>
  );
}
