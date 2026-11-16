'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';
import {
  ACTION_LABELS, ALL_ACTIONS, describeActivity, listActivity, listConnections, revokeConnection, updateConnection,
  type DomainRule, type ExtensionAction, type ExtensionConnection,
} from '@/lib/api/extension';
import { useAction, useLoader } from '@/lib/use-loader';

function Activity({ id }: { id: number }): ReactElement {
  const activity = useLoader((r) => listActivity(r, id), [id]);
  if (activity.loading && !activity.data) return <Loading />;
  return (
    <div>
      <ErrorNote message={activity.error} />
      {activity.data?.length === 0 ? <Empty>No activity yet.</Empty> : null}
      <ul aria-label="Extension activity">
        {activity.data?.map((e) => (
          <li key={e.id}>
            <span className="panel-muted">{formatDate(e.created_at)}</span> {describeActivity(e)}
            {e.outcome !== 'success' ? <> <Badge value={e.outcome} /></> : null}
          </li>
        ))}
      </ul>
      <p className="panel-muted">Page content is never stored in this history — only what was done, from which site, and what was filtered.</p>
    </div>
  );
}

function ConnectionCard({ c, onChanged }: { c: ExtensionConnection; onChanged: () => Promise<void> }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [showActivity, setShowActivity] = useState(false);
  const [domain, setDomain] = useState('');
  const [rule, setRule] = useState<DomainRule>('block');
  const { busy, act } = useAction(setError);
  const active = c.status === 'active';

  const save = async (body: Parameters<typeof updateConnection>[2]) => {
    if (await act(() => updateConnection(r, c.id, body))) await onChanged();
  };
  const toggleAction = (a: ExtensionAction) => {
    const next = c.permissions.actions.includes(a) ? c.permissions.actions.filter((x) => x !== a) : [...c.permissions.actions, a];
    void save({ actions: next });
  };
  const addRule = (event: FormEvent) => {
    event.preventDefault();
    if (!domain.trim()) return;
    void save({ domain_rules: { ...c.domain_rules, [domain.trim()]: rule } }).then(() => setDomain(''));
  };
  const removeRule = (d: string) => {
    const rest = Object.fromEntries(Object.entries(c.domain_rules).filter(([k]) => k !== d));
    void save({ domain_rules: rest });
  };

  return (
    <Card title={`${c.device_name} (${c.browser})`}>
      <ErrorNote message={error} />
      <p className="panel-muted">
        <Badge value={c.status.replace('_', ' ')} /> · {c.action_count} action(s) · last used {formatDate(c.last_used_at)} · connected {formatDate(c.created_at)}
        {c.key_expires_at ? ` · credential expires ${formatDate(c.key_expires_at)}` : ''}
      </p>
      {active ? (
        <>
          <fieldset disabled={busy}>
            <legend>Allowed actions</legend>
            {ALL_ACTIONS.map((a) => (
              <label key={a} className="panel-row">
                <input type="checkbox" checked={c.permissions.actions.includes(a)} onChange={() => toggleAction(a)} /> {ACTION_LABELS[a]}
              </label>
            ))}
            <label className="panel-row">
              <input type="checkbox" checked={c.permissions.page_content} onChange={(e) => void save({ page_content: e.target.checked })} />
              Allow whole-page text (previewed and approved each time unless you choose “always” for a site)
            </label>
          </fieldset>
          <h4>Site rules</h4>
          {Object.keys(c.domain_rules).length === 0 ? <Empty>No site rules. Add one to always block (or pre-approve) a site, including its subdomains.</Empty> : null}
          {Object.entries(c.domain_rules).map(([d, v]) => (
            <div key={d} className="panel-row">
              <span><strong>{d}</strong> <Badge value={v} /></span>
              <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => removeRule(d)} aria-label={`Remove rule for ${d}`}>Remove</button>
            </div>
          ))}
          <form className="panel-row" onSubmit={addRule}>
            <label>Site <input value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="example.com" maxLength={253} /></label>
            <label>Rule
              <select value={rule} onChange={(e) => setRule(e.target.value as DomainRule)}>
                <option value="block">Block</option><option value="allow">Allow page content</option>
              </select>
            </label>
            <button type="submit" className="button-secondary panel-button-sm" disabled={busy || !domain.trim()}>Add rule</button>
          </form>
        </>
      ) : null}
      <div className="panel-row">
        <button type="button" className="button-secondary panel-button-sm" onClick={() => setShowActivity((v) => !v)}>
          {showActivity ? 'Hide activity' : 'Show activity'}
        </button>
        {active ? (
          <button type="button" className="button-quiet panel-button-sm" disabled={busy}
            onClick={() => { if (window.confirm(`Revoke access for “${c.device_name}”? The extension is disconnected immediately.`)) void act(() => revokeConnection(r, c.id)).then(() => onChanged()); }}>
            Revoke access
          </button>
        ) : null}
      </div>
      {showActivity ? <Activity id={c.id} /> : null}
    </Card>
  );
}

export function ExtensionPanel(): ReactElement {
  const connections = useLoader((r) => listConnections(r), [], 20000);
  return (
    <PanelPage
      title="Browser extension"
      description="Connected browsers can send text you select (and pages you approve) to your agents, research and projects. Each connection has its own permissions, site rules, history and revocation."
    >
      <ErrorNote message={connections.error} />
      {connections.loading && !connections.data ? <Loading /> : null}
      {connections.data?.length === 0 ? (
        <Card><Empty>No browsers connected. Install the extension, open its options and choose Connect; you will approve the request on this site.</Empty></Card>
      ) : null}
      {connections.data?.map((c) => <ConnectionCard key={c.id} c={c} onChanged={connections.reload} />)}
    </PanelPage>
  );
}
