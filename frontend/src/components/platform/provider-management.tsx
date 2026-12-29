'use client';

import { useState } from 'react';
import type { FormEvent, ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import {
  getProviderOverview,
  updateModelPreferences,
  type ProviderModelStatus,
  type ProviderOverview,
} from '@/lib/api/providers';
import { useLoader } from '@/lib/use-loader';

type FallbackMode = 'platform' | 'custom' | 'none';
const MAX_FALLBACKS = 5;

function circuitLabel(state: string): string {
  if (state === 'half_open') return 'recovering';
  if (state === 'open') return 'tripped';
  return 'healthy';
}

function price(value: string | null): string {
  if (value === null) return 'unpriced';
  return `$${(Number(value) * 1_000_000).toFixed(2)} / 1M`;
}

/**
 * Provider Management: available providers and models with live circuit
 * state, plus the user's default model and fallback chain. Providers,
 * keys and the model allow-list are operator-managed; only permitted
 * model ids can be chosen here, and the server re-validates every save.
 */
export function ProviderManagement(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const overview = useLoader((r) => getProviderOverview(r), [], 30_000);
  const candidate = overview.data as unknown;
  const data = candidate && typeof candidate === 'object' && !Array.isArray(candidate)
    && Array.isArray((candidate as ProviderOverview).providers)
    && Array.isArray((candidate as ProviderOverview).models)
    && (candidate as ProviderOverview).preferences
    && typeof (candidate as ProviderOverview).preferences === 'object'
    ? (candidate as ProviderOverview)
    : null;
  return (
    <>
      <ErrorNote message={overview.error} />
      {overview.loading && !data ? <Card title="AI providers"><Loading /></Card> : null}
      {data ? (
        <>
          <ProviderStatusCard data={data} onRefresh={() => void overview.reload()} />
          {/* Remounts (re-reads the stored values) whenever they change. */}
          <PreferencesCard
            key={JSON.stringify([data.preferences.default_model, data.preferences.fallback_models])}
            data={data}
            save={async (body) => { await updateModelPreferences(requestAuthenticated, body); await overview.reload(); }}
          />
        </>
      ) : null}
    </>
  );
}

function ProviderStatusCard({ data, onRefresh }: { data: ProviderOverview; onRefresh: () => void }): ReactElement {
  return (
    <Card
      title="AI providers"
      actions={<button type="button" className="button-secondary panel-button-sm" onClick={onRefresh}>Refresh</button>}
    >
      <p className="panel-muted">
        Providers and credentials are configured by the platform operator. Availability reflects the circuit breakers of
        the server process answering this page; it updates as requests succeed or fail.
      </p>
      <div className="table-scroll"><table className="data-table" aria-label="Providers">
        <thead><tr><th>Provider</th><th>Configured</th><th>Circuit</th><th>Models</th><th>Status</th></tr></thead>
        <tbody>
          {data.providers.map((p) => (
            <tr key={p.provider_id}>
              <td>{p.display_name}</td>
              <td>{p.configured ? 'Yes' : 'No'}</td>
              <td><Badge value={circuitLabel(p.circuit_state)} />{p.consecutive_failures > 0 ? <span className="panel-muted"> {p.consecutive_failures} recent failures</span> : null}</td>
              <td>{p.model_count}</td>
              <td><Badge value={p.available ? 'available' : 'unavailable'} /></td>
            </tr>
          ))}
        </tbody>
      </table></div>
      <h3>Models</h3>
      {data.models.length === 0 ? <Empty>No models are permitted on this platform.</Empty> : (
        <div className="table-scroll"><table className="data-table" aria-label="Models">
          <thead><tr><th>Model</th><th>Provider</th><th>Routing tiers</th><th>Input</th><th>Output</th><th>Circuit</th><th>Latency</th><th>Failure rate</th></tr></thead>
          <tbody>
            {data.models.map((m) => (
              <tr key={m.model_id}>
                <td>
                  {m.display_name} <code className="panel-mono">{m.model_id}</code>
                  {m.model_id === data.platform_default_model ? <> <Badge value="platform default" /></> : null}
                </td>
                <td>{m.provider}</td>
                <td>{m.tiers.length ? m.tiers.join(', ') : '—'}</td>
                <td>{price(m.input_per_token_usd)}</td>
                <td>{price(m.output_per_token_usd)}</td>
                <td><Badge value={m.available ? circuitLabel(m.circuit_state) : 'unavailable'} /></td>
                <td>{m.latency_ms === null ? '—' : `${m.latency_ms} ms`}</td>
                <td>{m.calls ? `${(m.failure_rate * 100).toFixed(1)}% of ${m.calls}` : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </Card>
  );
}

function PreferencesCard({ data, save }: {
  data: ProviderOverview;
  save: (body: { default_model: string | null; fallback_models: string[] | null }) => Promise<void>;
}): ReactElement {
  const prefs = data.preferences;
  const [defaultModel, setDefaultModel] = useState(prefs.default_model ?? '');
  const [mode, setMode] = useState<FallbackMode>(prefs.fallback_models === null ? 'platform' : prefs.fallback_models.length ? 'custom' : 'none');
  const [chain, setChain] = useState<string[]>(prefs.fallback_models ?? []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const permitted = data.models.map((m) => m.model_id);
  const addable = data.models.filter((m: ProviderModelStatus) => !chain.includes(m.model_id));
  const [toAdd, setToAdd] = useState('');

  const move = (index: number, delta: number): void => {
    const next = [...chain];
    const target = index + delta;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    setChain(next);
  };

  const submit = async (event: FormEvent): Promise<void> => {
    event.preventDefault();
    setBusy(true); setError(null); setSaved(false);
    try {
      await save({
        default_model: defaultModel || null,
        fallback_models: mode === 'platform' ? null : mode === 'none' ? [] : chain,
      });
      setSaved(true);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Saving failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Model preferences">
      <form className="panel-stack" onSubmit={(e) => void submit(e)} aria-label="Model preferences">
        <p className="panel-muted">
          Applies to chat, agents, Goal Runs and workflows whenever no model is chosen explicitly. A model picked in the
          chat composer, a workflow step&apos;s model, a project default or a custom agent&apos;s model always takes precedence.
        </p>
        {prefs.withdrawn_models.length ? (
          <p className="panel-muted" role="status"><strong>Note:</strong> 
            No longer permitted and ignored: {prefs.withdrawn_models.join(', ')}. Save to remove them.
          </p>
        ) : null}
        <label className="field">
          <span className="field-label">Default model</span>
          <select className="field-control" value={defaultModel} onChange={(e) => setDefaultModel(e.target.value)}>
            <option value="">Automatic (platform routing)</option>
            {data.models.map((m) => <option key={m.model_id} value={m.model_id}>{m.display_name} ({m.model_id})</option>)}
          </select>
        </label>
        <fieldset className="panel-stack">
          <legend className="field-label">When a model fails</legend>
          <label><input type="radio" name="fallback-mode" checked={mode === 'platform'} onChange={() => setMode('platform')} /> Use the platform fallback chain{data.platform_fallbacks.length ? ` (${data.platform_fallbacks.join(' → ')})` : ' (none configured)'}</label>
          <label><input type="radio" name="fallback-mode" checked={mode === 'custom'} onChange={() => setMode('custom')} /> Try my own ordered list</label>
          <label><input type="radio" name="fallback-mode" checked={mode === 'none'} onChange={() => setMode('none')} /> Do not fall back</label>
        </fieldset>
        {mode === 'custom' ? (
          <div className="panel-stack">
            {chain.length === 0 ? <Empty>Add at least one model, or choose another option.</Empty> : (
              <ol aria-label="Fallback order">
                {chain.map((model, i) => (
                  <li key={model} className="panel-row">
                    <code className="panel-mono">{model}</code>
                    {!permitted.includes(model) ? <Badge value="not permitted" /> : null}
                    <button type="button" className="button-secondary panel-button-sm" aria-label={`Move ${model} up`} disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
                    <button type="button" className="button-secondary panel-button-sm" aria-label={`Move ${model} down`} disabled={i === chain.length - 1} onClick={() => move(i, 1)}>↓</button>
                    <button type="button" className="button-secondary panel-button-sm" aria-label={`Remove ${model}`} onClick={() => setChain(chain.filter((m) => m !== model))}>Remove</button>
                  </li>
                ))}
              </ol>
            )}
            {chain.length < MAX_FALLBACKS && addable.length ? (
              <div className="panel-row">
                <select aria-label="Fallback model to add" className="field-control" style={{ width: 'auto' }} value={toAdd} onChange={(e) => setToAdd(e.target.value)}>
                  <option value="">Choose a model…</option>
                  {addable.map((m) => <option key={m.model_id} value={m.model_id}>{m.model_id}</option>)}
                </select>
                <button type="button" className="button-secondary panel-button-sm" disabled={!toAdd} onClick={() => { setChain([...chain, toAdd]); setToAdd(''); }}>Add</button>
              </div>
            ) : null}
          </div>
        ) : null}
        <ErrorNote message={error} />
        {saved ? <p className="panel-muted" role="status">Preferences saved.</p> : null}
        <div className="panel-row">
          <button type="submit" className="button-primary panel-button-sm" disabled={busy || (mode === 'custom' && chain.length === 0)}>Save preferences</button>
        </div>
      </form>
    </Card>
  );
}
