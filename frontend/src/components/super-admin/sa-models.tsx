'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Card, ErrorNote, Loading } from '@/components/ui/panel';
import { saModels, saPutSetting, type SaModelPolicy } from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

/** Platform model allow-list, default model and fallback chain. The server
 * accepts only models the deployment configures and re-validates the
 * whole policy on save; this form only narrows that catalog. */
export function SaModels({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const loaded = useLoader((req) => saModels(req));
  const [draft, setDraft] = useState<SaModelPolicy | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const data = loaded.data;
  if (!data) return <><ErrorNote message={loaded.error} /><Loading /></>;
  const policy = draft ?? data.policy;
  const restrict = policy.allowed_models !== null;
  const allowed = new Set(policy.allowed_models ?? data.configured_models);
  const set = (p: Partial<SaModelPolicy>) => setDraft({ ...policy, ...p });

  const toggle = (model: string, on: boolean) => {
    const next = data.configured_models.filter((m) => (m === model ? on : allowed.has(m)));
    set({
      allowed_models: next,
      default_model: policy.default_model && !next.includes(policy.default_model) ? null : policy.default_model,
      fallback_models: policy.fallback_models?.filter((m) => next.includes(m)) ?? null,
    });
  };
  const save = async (value: SaModelPolicy) => {
    setError(null); setSaved(null);
    try {
      await saPutSetting(r, 'model_policy', value);
      setSaved('Model policy saved. Every API server and worker applies it within about 10 seconds.');
      setDraft(null); await loaded.reload();
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed'); }
  };
  const fallbackText = (policy.fallback_models ?? []).join(', ');

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {saved ? <div className="badge badge-ok" role="status">{saved}</div> : null}
      <Card title="Effective now">
        <p className="panel-muted">Default model: <code>{data.effective_default_model}</code> · Allowed: {data.effective_allowed_models.length} of {data.configured_models.length} configured · Fallback chain: {data.effective_fallbacks.length ? data.effective_fallbacks.join(' → ') : 'none'}</p>
        <p className="panel-muted">The catalog itself (and provider keys) comes from server configuration. Here you can only withdraw configured models or change routing; an unconfigured model can never be added.</p>
      </Card>
      <Card title="Allow-list">
        <label className="panel-row"><input type="checkbox" checked={restrict} onChange={(e) => set(e.target.checked ? { allowed_models: [...data.configured_models] } : { allowed_models: null, default_model: null, fallback_models: null })} /> Restrict the models users, agents, workflows and Goal Runs may use</label>
        {restrict ? (
          <ul className="sa-model-list">
            {data.configured_models.map((m) => (
              <li key={m}><label className="panel-row"><input type="checkbox" checked={allowed.has(m)} onChange={(e) => toggle(m, e.target.checked)} /> <code>{m}</code>{m === data.environment_default_model ? <span className="badge">environment default</span> : null}</label></li>
            ))}
          </ul>
        ) : <p className="panel-muted">Every configured model is allowed.</p>}
      </Card>
      <Card title="Routing and fallback">
        <label className="field-label">Default model
          <select className="field-control" value={policy.default_model ?? ''} onChange={(e) => set({ default_model: e.target.value || null })}>
            <option value="">Environment default ({data.environment_default_model})</option>
            {[...allowed].map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        <label className="panel-row"><input type="checkbox" checked={policy.fallback_models !== null} onChange={(e) => set({ fallback_models: e.target.checked ? [] : null })} /> Override the environment fallback chain ({data.environment_fallbacks.join(' → ') || 'none'})</label>
        {policy.fallback_models !== null ? (
          <label className="field-label">Fallback models, in order (comma separated, at most 5, each must be allowed)
            <input className="field-control" value={fallbackText} onChange={(e) => set({ fallback_models: e.target.value.split(',').map((s) => s.trim()).filter(Boolean) })} />
          </label>
        ) : null}
        <p className="panel-muted">A user’s own fallback preference still applies, filtered to the allowed models. Queued work that named a withdrawn model runs on the default model instead.</p>
        <div className="panel-row">
          <button type="button" className="button-primary" disabled={!draft} onClick={() => confirm({ title: 'Apply model policy?', body: 'Requests naming a withdrawn model are refused or routed to the default model within about 10 seconds.', confirmLabel: 'Apply policy', onConfirm: () => save(policy) })}>Save policy</button>
          <button type="button" className="button-secondary" disabled={!draft} onClick={() => setDraft(null)}>Discard changes</button>
          <button type="button" className="button-quiet" onClick={() => confirm({ title: 'Reset to environment configuration?', body: 'Removes the platform policy; every configured model becomes allowed again.', confirmLabel: 'Reset', onConfirm: () => save({ allowed_models: null, default_model: null, fallback_models: null }) })}>Reset to environment</button>
        </div>
      </Card>
    </div>
  );
}
