'use client';

import type { ReactElement } from 'react';

import { getAgents, getModels } from '@/lib/api/catalog';
import { getMe } from '@/lib/api/platform';
import { useLoader } from '@/lib/use-loader';
import { AdminBilling } from '@/components/platform/billing-admin';
import { OpsPanel } from '@/components/platform/ops-panel';
import { AdminPanel } from '@/components/platform/admin-panel';
import { AgentsPanel } from '@/components/platform/agents-panel';
import { EvaluationsPanel } from '@/components/platform/evaluations-panel';
import { Empty, Loading, PanelPage } from '@/components/ui/panel';

export function AgentsPageBody(): ReactElement {
  const me = useLoader((r) => getMe(r));
  if (me.loading && !me.data) return <Loading />;
  return <AgentsPanel canModerate={Boolean(me.data?.permissions.includes('admin:agents:moderate'))} />;
}

export function EvaluationsPageBody(): ReactElement {
  const catalog = useLoader(async (r) => ({ agents: await getAgents(r), models: await getModels(r) }));
  if (!catalog.data) return catalog.error ? <PanelPage title="Evaluations"><Empty>{catalog.error}</Empty></PanelPage> : <Loading />;
  return (
    <EvaluationsPanel
      agentOptions={catalog.data.agents.map((a) => ({ id: a.agent_id, label: a.display_name }))}
      modelOptions={catalog.data.models.map((m) => m.model_id)}
    />
  );
}

export function AdminPageBody(): ReactElement {
  const me = useLoader((r) => getMe(r));
  if (me.loading && !me.data) return <Loading />;
  if (!me.data?.permissions.includes('admin:system:read')) {
    return <PanelPage title="Administration"><Empty>You do not have access to this page.</Empty></PanelPage>;
  }
  return (
    <>
      <AdminPanel />
      {me.data.permissions.includes('admin:billing:read') ? <AdminBilling /> : null}
      {me.data.permissions.includes('admin:ops:read') ? (
        <PanelPage title="Operations" description="Live service health, queues, workers, backups and alerting. Read from the operations API.">
          <OpsPanel canWrite={me.data.permissions.includes('admin:ops:write')} />
        </PanelPage>
      ) : null}
    </>
  );
}
