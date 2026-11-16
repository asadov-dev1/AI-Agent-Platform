'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import { getAgents } from '@/lib/api/catalog';
import {
  can, deleteSso, getPolicies, getQuota, getSso, getUsage, listAudit, putSso, setPolicies, setQuota, setSecurity,
  type AssignableRole, type Organization, type OrgPolicies,
} from '@/lib/api/organizations';
import { useAction, useLoader } from '@/lib/use-loader';
import { ROLES } from '@/components/platform/organization-members';

/** Form state that re-seeds from server data when it changes (the documented
 *  "adjust state while rendering" pattern, not an effect). */
function useDraft<S, T>(source: S | null, derive: (s: S) => T, empty: T): [T, (v: T) => void] {
  const [state, setState] = useState<{ src: S | null; value: T }>({ src: null, value: empty });
  if (source !== null && state.src !== source) setState({ src: source, value: derive(source) });
  return [state.value, (value: T) => setState((prev) => ({ ...prev, value }))];
}

function Allowlist({ label, mode, selected, options, disabled, onChange }: {
  label: string; mode: 'open' | 'allowlist'; selected: string[]; options: string[]; disabled: boolean;
  onChange: (mode: 'open' | 'allowlist', selected: string[]) => void;
}): ReactElement {
  const universe = Array.from(new Set([...options, ...selected])).sort();
  return (
    <fieldset className="panel-stack" disabled={disabled}>
      <legend className="panel-card-title">{label}</legend>
      <label className="panel-row">
        <input type="checkbox" checked={mode === 'allowlist'} onChange={(e) => onChange(e.target.checked ? 'allowlist' : 'open', selected)} />
        Only allow the items checked below
      </label>
      {mode === 'allowlist' && universe.length === 0 ? <p className="panel-muted">Nothing is allowed — every use is blocked.</p> : null}
      {mode === 'allowlist' ? universe.map((item) => (
        <label key={item} className="panel-row">
          <input type="checkbox" checked={selected.includes(item)}
            onChange={(e) => onChange(mode, e.target.checked ? [...selected, item] : selected.filter((s) => s !== item))} />
          <code className="panel-mono">{item}</code>
        </label>
      )) : <p className="panel-muted">Open: members may use anything the platform allows them.</p>}
    </fieldset>
  );
}

/** Access policies and security settings (MFA enforcement, session limit). */
export function OrganizationPolicies({ org, onChanged }: { org: Organization; onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [hours, setHours] = useState(org.session_max_age_hours ? String(org.session_max_age_hours) : '');
  const policies = useLoader((req) => getPolicies(req, org.id), [org.id]);
  const agents = useLoader((req) => getAgents(req), []);
  const { busy, act } = useAction(setError);
  const [draft, setDraft] = useDraft<OrgPolicies, OrgPolicies | null>(policies.data, (p) => p, null);
  const manage = can(org, 'org:policies:manage');
  const secure = can(org, 'org:security:manage');

  const savePolicies = async () => {
    if (!draft) return;
    setError(null);
    if (await act(() => setPolicies(r, org.id, draft))) await policies.reload();
  };
  const saveSecurity = async (body: { require_mfa?: boolean; session_max_age_hours?: number; clear_session_limit?: boolean }) => {
    setError(null);
    if (await act(() => setSecurity(r, org.id, body))) onChanged();
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? policies.error} />
      <Card title="Agent and integration access policies">
        {!draft ? <Loading /> : (
          <>
            <Allowlist label="Agents" mode={draft.agent_policy_mode} selected={draft.allowed_agents} disabled={!manage || busy}
              options={(agents.data ?? []).map((a) => a.agent_id)}
              onChange={(mode, sel) => setDraft({ ...draft, agent_policy_mode: mode, allowed_agents: sel })} />
            <Allowlist label="Integrations (marketplace tools)" mode={draft.integration_policy_mode} selected={draft.allowed_integrations} disabled={!manage || busy}
              options={[]}
              onChange={(mode, sel) => setDraft({ ...draft, integration_policy_mode: mode, allowed_integrations: sel })} />
            {draft.integration_policy_mode === 'allowlist' && manage ? (
              <IntegrationAdder onAdd={(k) => setDraft({ ...draft, allowed_integrations: Array.from(new Set([...draft.allowed_integrations, k])) })} />
            ) : null}
            <p className="panel-muted">Policies apply to chats and tool runs inside this organization’s projects. Personal projects are unaffected.</p>
            {manage ? <div><button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void savePolicies()}>Save policies</button></div> : <p className="panel-muted">Only administrators can change policies.</p>}
          </>
        )}
      </Card>

      <Card title="Security">
        <label className="panel-row">
          <input type="checkbox" checked={org.require_mfa} disabled={!secure || busy} onChange={(e) => void saveSecurity({ require_mfa: e.target.checked })} />
          Require multi-factor authentication for every member
        </label>
        <p className="panel-muted">Members without MFA are blocked from this organization’s data until they enrol. Enable it on your own account first.</p>
        <div className="panel-row">
          <label className="auth-label" htmlFor="session-hours">Maximum session length (hours)</label>
          <input id="session-hours" className="field-control" style={{ width: '8rem' }} inputMode="numeric" value={hours} disabled={!secure} onChange={(e) => setHours(e.target.value)} placeholder="No limit" />
          <button type="button" className="button-secondary panel-button-sm" disabled={!secure || busy || !hours}
            onClick={() => void saveSecurity({ session_max_age_hours: Number(hours) })}>Apply</button>
          <button type="button" className="button-quiet panel-button-sm" disabled={!secure || busy || !org.session_max_age_hours}
            onClick={() => { setHours(''); void saveSecurity({ clear_session_limit: true }); }}>Remove limit</button>
        </div>
        <p className="panel-muted">Sessions older than this must sign in again at their next refresh. Current: {org.session_max_age_hours ? `${org.session_max_age_hours} h` : 'no limit'}.</p>
      </Card>
    </div>
  );
}

function IntegrationAdder({ onAdd }: { onAdd: (key: string) => void }): ReactElement {
  const [key, setKey] = useState('');
  return (
    <div className="panel-row">
      <label className="auth-label" htmlFor="integration-key">Add integration key</label>
      <input id="integration-key" className="field-control" style={{ width: '16rem' }} placeholder="marketplace:listing-slug" value={key} onChange={(e) => setKey(e.target.value)} />
      <button type="button" className="button-secondary panel-button-sm" disabled={!key.trim()} onClick={() => { onAdd(key.trim()); setKey(''); }}>Add</button>
    </div>
  );
}

/** Team quota limits + usage analytics. */
export function OrganizationUsage({ org }: { org: Organization }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [days, setDays] = useState(30);
  const quota = useLoader((req) => getQuota(req, org.id), [org.id]);
  const [limits, setLimits] = useDraft(quota.data, (q) => ({
    tokens: q.monthly_token_limit ? String(q.monthly_token_limit) : '', cost: Number(q.monthly_cost_limit_usd) ? q.monthly_cost_limit_usd : '',
    messages: q.daily_message_limit ? String(q.daily_message_limit) : '', member: q.member_daily_message_limit ? String(q.member_daily_message_limit) : '',
  }), { tokens: '', cost: '', messages: '', member: '' });
  const usage = useLoader((req) => getUsage(req, org.id, days), [org.id, days]);
  const { busy, act } = useAction(setError);
  const manage = can(org, 'org:quota:manage');

  const num = (s: string) => (s.trim() === '' ? null : Number(s));
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => setQuota(r, org.id, {
      monthly_token_limit: num(limits.tokens), monthly_cost_limit_usd: limits.cost.trim() === '' ? null : limits.cost.trim(),
      daily_message_limit: num(limits.messages), member_daily_message_limit: num(limits.member),
    }))) await quota.reload();
  };
  const q = quota.data;
  const u = usage.data;
  const maxDay = Math.max(1, ...(u?.by_day ?? []).map((d) => d.tokens));

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? quota.error ?? usage.error} />
      <Card title="Team quota" actions={q?.exceeded ? <Badge value="denied" /> : undefined}>
        {q ? (
          <p className="panel-muted">
            This month: {q.monthly_tokens_used} tokens{q.monthly_token_limit ? ` of ${q.monthly_token_limit}` : ''} · ${q.monthly_cost_used_usd}{Number(q.monthly_cost_limit_usd) ? ` of $${q.monthly_cost_limit_usd}` : ''} ·
            today: {q.daily_messages_used} messages{q.daily_message_limit ? ` of ${q.daily_message_limit}` : ''}.
            {q.exceeded ? ` Limit reached: ${q.exceeded}.` : ''}
          </p>
        ) : <Loading />}
        <form className="panel-row" onSubmit={(e) => void save(e)} aria-label="Team quota limits">
          {([['tokens', 'Monthly tokens'], ['cost', 'Monthly cost (USD)'], ['messages', 'Daily messages (team)'], ['member', 'Daily messages (per member)']] as const).map(([key, label]) => (
            <label key={key} className="panel-stack"><span className="auth-label">{label}</span>
              <input className="field-control" style={{ width: '11rem' }} inputMode="decimal" disabled={!manage} placeholder="Unlimited" value={limits[key]}
                onChange={(e) => setLimits({ ...limits, [key]: e.target.value })} /></label>
          ))}
          {manage ? <button type="submit" className="button-primary panel-button-sm" disabled={busy}>Save limits</button> : null}
        </form>
        <p className="panel-muted">Empty or 0 means unlimited. Limits count only activity in this organization’s projects, on top of each member’s personal quota.</p>
      </Card>

      <Card title="Usage" actions={
        <select aria-label="Period" className="field-control" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={7}>7 days</option><option value={30}>30 days</option><option value={90}>90 days</option>
        </select>}>
        {usage.loading && !u ? <Loading /> : null}
        {u ? (
          <>
            <p>{u.total_tokens} tokens · ${u.total_cost_usd} · {u.messages} messages in the last {u.period_days} days.</p>
            <div className="panel-row" role="img" aria-label="Tokens per day" style={{ alignItems: 'flex-end', gap: 3 }}>
              {u.by_day.map((d) => (
                <span key={d.day} title={`${d.day.slice(0, 10)}: ${d.tokens} tokens`}
                  style={{ display: 'inline-block', width: 14, height: 4 + Math.round((d.tokens / maxDay) * 44), background: 'var(--accent)', borderRadius: 2 }} />
              ))}
            </div>
            {u.by_member.length === 0 ? <Empty>No usage recorded in this period.</Empty> : (
              <div className="table-scroll"><table className="data-table">
                <thead><tr><th>Member</th><th>Requests</th><th>Tokens</th><th>Cost</th></tr></thead>
                <tbody>{u.by_member.map((m) => <tr key={m.user_id}><td>{m.username}</td><td>{m.requests}</td><td>{m.tokens}</td><td>${m.cost_usd}</td></tr>)}</tbody>
              </table></div>
            )}
          </>
        ) : null}
      </Card>
    </div>
  );
}

/** Organization audit trail (administrators). */
export function OrganizationAudit({ org }: { org: Organization }): ReactElement {
  const [outcome, setOutcome] = useState('');
  const [action, setAction] = useState('');
  const audit = useLoader((req) => listAudit(req, org.id, { action: action || undefined, outcome: outcome || undefined }), [org.id, action, outcome]);
  return (
    <Card title="Audit log" actions={
      <div className="panel-row">
        <input aria-label="Filter by action" className="field-control" style={{ width: '12rem' }} placeholder="e.g. org.member_removed" value={action} onChange={(e) => setAction(e.target.value)} />
        <select aria-label="Filter by outcome" className="field-control" value={outcome} onChange={(e) => setOutcome(e.target.value)}>
          <option value="">All outcomes</option><option value="success">Success</option><option value="failure">Failure</option><option value="denied">Denied</option>
        </select>
      </div>}>
      <ErrorNote message={audit.error} />
      {audit.loading && !audit.data ? <Loading /> : null}
      {audit.data && audit.data.length === 0 ? <Empty>No matching events.</Empty> : null}
      {audit.data && audit.data.length > 0 ? (
        <div className="table-scroll"><table className="data-table">
          <thead><tr><th>When</th><th>Actor</th><th>Action</th><th>Resource</th><th>Outcome</th><th>Details</th></tr></thead>
          <tbody>
            {audit.data.map((e) => (
              <tr key={e.id}>
                <td>{formatDate(e.created_at)}</td><td>{e.actor_user_id ?? '—'}</td><td><code className="panel-mono">{e.action}</code></td>
                <td>{e.resource_type ? `${e.resource_type} ${e.resource_id ?? ''}` : '—'}</td><td><Badge value={e.outcome} /></td>
                <td><code className="panel-mono">{Object.keys(e.details).length ? JSON.stringify(e.details) : ''}</code></td>
              </tr>
            ))}
          </tbody>
        </table></div>
      ) : null}
    </Card>
  );
}

/** OpenID Connect single sign-on configuration. */
export function OrganizationSso({ org }: { org: Organization }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const sso = useLoader((req) => getSso(req, org.id), [org.id]);
  const [form, setForm] = useDraft(sso.data, (c) => ({
    issuer: c.issuer, client_id: c.client_id, client_secret: '', domains: c.allowed_email_domains.join(', '), role: c.default_role, enabled: c.enabled,
  }), { issuer: '', client_id: '', client_secret: '', domains: '', role: 'member' as AssignableRole, enabled: false });
  const { busy, act } = useAction(setError);
  const manage = can(org, 'org:sso:manage');

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => putSso(r, org.id, {
      issuer: form.issuer.trim(), client_id: form.client_id.trim(), ...(form.client_secret ? { client_secret: form.client_secret } : {}),
      allowed_email_domains: form.domains.split(',').map((d) => d.trim()).filter(Boolean), default_role: form.role, enabled: form.enabled,
    }))) { setForm({ ...form, client_secret: '' }); await sso.reload(); }
  };

  return (
    <Card title="Single sign-on (OpenID Connect)" actions={sso.data ? <Badge value={sso.data.enabled ? 'enabled' : 'disabled'} /> : undefined}>
      <ErrorNote message={error ?? sso.error} />
      {!manage ? <p className="panel-muted">Only administrators can configure single sign-on.</p> : (
        <form className="panel-stack" onSubmit={(e) => void save(e)} aria-label="Single sign-on settings">
          <label className="auth-label" htmlFor="sso-issuer">Issuer URL (https)</label>
          <input id="sso-issuer" className="field-control" value={form.issuer} onChange={(e) => setForm({ ...form, issuer: e.target.value })} required placeholder="https://login.example.com" />
          <label className="auth-label" htmlFor="sso-client">Client ID</label>
          <input id="sso-client" className="field-control" value={form.client_id} onChange={(e) => setForm({ ...form, client_id: e.target.value })} required />
          <label className="auth-label" htmlFor="sso-secret">Client secret {sso.data?.client_secret_set ? '(stored — leave blank to keep)' : ''}</label>
          <input id="sso-secret" className="field-control" type="password" autoComplete="off" value={form.client_secret} onChange={(e) => setForm({ ...form, client_secret: e.target.value })} required={!sso.data} />
          <label className="auth-label" htmlFor="sso-domains">Allowed email domains (comma separated; empty = any)</label>
          <input id="sso-domains" className="field-control" value={form.domains} onChange={(e) => setForm({ ...form, domains: e.target.value })} placeholder="example.com" />
          <label className="auth-label" htmlFor="sso-role">Role for newly provisioned members</label>
          <select id="sso-role" className="field-control" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as AssignableRole })}>
            {ROLES.map((x) => <option key={x} value={x}>{x}</option>)}
          </select>
          <label className="panel-row"><input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} /> Enable single sign-on</label>
          <p className="panel-muted">Redirect URI to register at your provider: <code className="panel-mono">{typeof window === 'undefined' ? '' : `${window.location.origin}/sso/callback`}</code>. Members sign in from the login page using the slug <code className="panel-mono">{org.slug}</code>. Enforce MFA at your identity provider; an SSO sign-in satisfies this organization’s MFA requirement.</p>
          <div className="panel-row">
            <button type="submit" className="button-primary panel-button-sm" disabled={busy}>Save</button>
            {sso.data ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => deleteSso(r, org.id)).then(() => sso.reload())}>Remove configuration</button> : null}
          </div>
        </form>
      )}
    </Card>
  );
}
