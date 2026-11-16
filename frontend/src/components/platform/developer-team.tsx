'use client';

import Link from 'next/link';
import { useState, type ReactElement } from 'react';

import { OrganizationShared } from '@/components/platform/organization-shared';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import { getPolicies, listOrganizations } from '@/lib/api/organizations';
import { getMe } from '@/lib/api/platform';
import { useLoader } from '@/lib/use-loader';

/** Developer-portal view of the team: which agents/integrations the organization permits, and the shared agent & workflow library. */
export function DeveloperTeam(): ReactElement {
  const orgs = useLoader((r) => listOrganizations(r));
  const me = useLoader((r) => getMe(r));
  const [selected, setSelected] = useState<number | null>(null);
  const list = orgs.data ?? [];
  const org = list.find((o) => o.id === selected) ?? list[0] ?? null;
  const policies = useLoader((r) => (org ? getPolicies(r, org.id) : Promise.resolve(null)), [org?.id]);

  if (orgs.loading && !orgs.data) return <Loading />;
  if (!org) return <Empty>You are not in an organization. <Link className="text-link" href="/organizations">Create or join one</Link> to share agents and workflows with a team.</Empty>;
  return (
    <div className="panel-stack">
      <ErrorNote message={orgs.error ?? policies.error} />
      <div className="panel-row">
        <label className="auth-label" htmlFor="team-org">Organization</label>
        <select id="team-org" className="field-control" style={{ width: '16rem' }} value={org.id} onChange={(e) => setSelected(Number(e.target.value))}>
          {list.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
        </select>
        <Badge value={org.role} />
        <Link className="text-link" href="/organizations">Manage organization</Link>
      </div>
      {policies.data ? (
        <Card title="What your organization permits">
          <p>Agents: {policies.data.agent_policy_mode === 'open' ? 'any' : policies.data.allowed_agents.join(', ') || 'none'}</p>
          <p>Integrations: {policies.data.integration_policy_mode === 'open' ? 'any' : policies.data.allowed_integrations.join(', ') || 'none'}</p>
        </Card>
      ) : null}
      <OrganizationShared org={org} userId={me.data?.id ?? null} />
    </div>
  );
}
