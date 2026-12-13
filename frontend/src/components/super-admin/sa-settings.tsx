'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Card, ErrorNote, Loading } from '@/components/ui/panel';
import { saPutSetting, saSettings, type SaSettings } from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

const FLAG_LABELS: Record<string, string> = {
  marketplace: 'Marketplace (browse, install, publish)', browser_automation: 'Browser automation', code_workspace: 'Coding workspace',
  research: 'Deep research', workflows: 'Workflows', public_demo: 'Public interactive demo',
};

export function SaSettings({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const loaded = useLoader((req) => saSettings(req));
  const [draft, setDraft] = useState<SaSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const base = draft ?? loaded.data;
  if (!base) return <><ErrorNote message={loaded.error} /><Loading /></>;

  const save = async <K extends keyof SaSettings>(key: K) => {
    setError(null); setSaved(null);
    try { await saPutSetting(r, key, base[key]); setSaved(`Saved ${String(key).replace('_', ' ')}. Takes effect on every server within about 10 seconds.`); await loaded.reload(); setDraft(null); }
    catch (e) { setError(e instanceof Error ? e.message : 'Save failed'); }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {saved ? <div className="badge badge-ok" role="status">{saved}</div> : null}
      <Card title="Maintenance mode">
        <p className="panel-muted">While on, the API answers 503 to everything except sign-in, health checks, payment webhooks, the public site and this control center.</p>
        <label className="panel-row"><input type="checkbox" checked={base.maintenance.enabled} onChange={(e) => setDraft({ ...base, maintenance: { ...base.maintenance, enabled: e.target.checked } })} /> Maintenance mode enabled</label>
        <label className="field-label">Message shown to users<input className="field-control" maxLength={300} value={base.maintenance.message} onChange={(e) => setDraft({ ...base, maintenance: { ...base.maintenance, message: e.target.value } })} /></label>
        <button type="button" className="button-primary" onClick={() => base.maintenance.enabled && !loaded.data?.maintenance.enabled
          ? confirm({ title: 'Enable maintenance mode?', body: 'All users lose API access until you turn it off.', confirmLabel: 'Enable', danger: true, onConfirm: () => save('maintenance') })
          : void save('maintenance')}>Save maintenance</button>
      </Card>
      <Card title="Registration policy">
        <label className="field-label">Mode<select className="field-control" value={base.registration.mode} onChange={(e) => setDraft({ ...base, registration: { ...base.registration, mode: e.target.value as 'open' | 'closed' } })}><option value="open">Open — anyone can register</option><option value="closed">Closed — no self-registration</option></select></label>
        <label className="field-label">Message when closed<input className="field-control" maxLength={300} value={base.registration.message} onChange={(e) => setDraft({ ...base, registration: { ...base.registration, message: e.target.value } })} /></label>
        <button type="button" className="button-primary" onClick={() => void save('registration')}>Save registration</button>
      </Card>
      <Card title="Announcement banner">
        <label className="panel-row"><input type="checkbox" checked={base.announcement.enabled} onChange={(e) => setDraft({ ...base, announcement: { ...base.announcement, enabled: e.target.checked } })} /> Show the announcement</label>
        <label className="field-label">Where<select className="field-control" value={base.announcement.audience ?? 'both'} onChange={(e) => setDraft({ ...base, announcement: { ...base.announcement, audience: e.target.value as SaSettings['announcement']['audience'] } })}><option value="both">Public website and signed-in app</option><option value="public">Public website only</option><option value="app">Signed-in app only</option></select></label>
        <label className="field-label">Level<select className="field-control" value={base.announcement.level} onChange={(e) => setDraft({ ...base, announcement: { ...base.announcement, level: e.target.value as SaSettings['announcement']['level'] } })}><option value="info">Info</option><option value="warning">Warning</option><option value="critical">Critical</option></select></label>
        <label className="field-label">Message<input className="field-control" maxLength={500} value={base.announcement.message} onChange={(e) => setDraft({ ...base, announcement: { ...base.announcement, message: e.target.value } })} /></label>
        <button type="button" className="button-primary" onClick={() => void save('announcement')}>Save announcement</button>
      </Card>
      <Card title="Feature flags">
        <p className="panel-muted">A disabled feature is refused by the API (403 feature_disabled), not merely hidden.</p>
        {Object.keys(FLAG_LABELS).map((k) => (
          <label key={k} className="panel-row"><input type="checkbox" checked={base.feature_flags[k] ?? true} onChange={(e) => setDraft({ ...base, feature_flags: { ...base.feature_flags, [k]: e.target.checked } })} /> {FLAG_LABELS[k]}</label>
        ))}
        <button type="button" className="button-primary" onClick={() => confirm({ title: 'Save feature flags?', body: 'Users of a disabled feature are refused immediately (within ~10 seconds).', confirmLabel: 'Save flags', onConfirm: () => save('feature_flags') })}>Save feature flags</button>
      </Card>
    </div>
  );
}
