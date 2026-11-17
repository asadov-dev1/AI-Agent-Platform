'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  acknowledgeAlert, evaluateAlerts, getOpsSummary, listAlertRules, listOpsAlerts, updateAlertRule,
  type OpsSummary, type Section,
} from '@/lib/api/ops';
import { useAction, useLoader } from '@/lib/use-loader';

function age(seconds: number | undefined): string {
  if (seconds === undefined) return 'unknown';
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

function scalar(v: unknown): string {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

/** Renders a collector section; an {error} section is shown as unavailable, never as healthy. */
function SectionRows({ name, section }: { name: string; section: Section | undefined }): ReactElement {
  if (!section) return <div className="panel-row"><strong>{name}</strong> <Badge value="no data" /></div>;
  if (section.error) return <div className="panel-row"><strong>{name}</strong> <Badge value={`unavailable: ${section.error}`} /></div>;
  const entries = Object.entries(section).filter(([, v]) => typeof v !== 'object' || v === null).slice(0, 10);
  return (
    <div className="panel-row">
      <div>
        <strong>{name}</strong>
        <div className="panel-muted">{entries.map(([k, v]) => `${k.replace(/_/g, ' ')}: ${scalar(v)}`).join(' · ') || 'ok'}</div>
      </div>
    </div>
  );
}

export function OpsPanel({ canWrite }: { canWrite: boolean }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const summary = useLoader((req) => getOpsSummary(req), [], 30000);
  const alerts = useLoader((req) => listOpsAlerts(req, 'firing'), [], 30000);
  const rules = useLoader((req) => listAlertRules(req), []);
  const s: OpsSummary | null = summary.data;

  const ack = async (id: number) => { if (await act(() => acknowledgeAlert(r, id))) await alerts.reload(); };
  const evaluate = async () => {
    setNotice(null);
    if (await act(() => evaluateAlerts(r))) { setNotice('Alert evaluation completed.'); await Promise.all([alerts.reload(), summary.reload()]); }
  };
  const toggleRule = async (key: string, enabled: boolean) => {
    if (await act(() => updateAlertRule(r, key, { enabled }))) await rules.reload();
  };
  const resetRule = async (key: string) => {
    if (await act(() => updateAlertRule(r, key, { reset: true }))) await rules.reload();
  };

  return (
    <>
      <ErrorNote message={error ?? summary.error ?? alerts.error ?? rules.error} />
      {notice ? <p role="status">{notice}</p> : null}
      <Card
        title="Service health"
        actions={canWrite ? (
          <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void evaluate()}>
            Evaluate alerts now
          </button>
        ) : null}
      >
        {summary.loading && !s ? <Loading /> : null}
        {s ? (
          <>
            <p className="panel-muted">
              Release {s.release.version} ({s.release.commit || 'no commit'}) · {s.release.environment} · snapshot {formatDate(s.generated_at)}
            </p>
            <p>
              Firing alerts: <Badge value={`page ${s.alerts_firing.page}`} /> <Badge value={`warn ${s.alerts_firing.warn}`} />{' '}
              <Badge value={`info ${s.alerts_firing.info}`} />
            </p>
            <SectionRows name="Database" section={s.database} />
            <SectionRows name="Database pool" section={s.database_pool} />
            <SectionRows name="Redis" section={s.redis} />
            <SectionRows name="Executions" section={s.executions} />
            <SectionRows name="Outbox" section={s.outbox} />
            <SectionRows name="Background jobs" section={s.jobs} />
            <SectionRows name="Sandbox" section={s.sandbox} />
            <SectionRows name="Browser" section={s.browser} />
            <SectionRows name="Billing" section={s.billing} />
            <SectionRows name="Resources" section={s.resources} />
          </>
        ) : null}
      </Card>

      {s ? (
        <Card title="Queues and workers">
          {s.queues.error ? <p><Badge value={`queues unavailable: ${s.queues.error}`} /></p> : (
            <p>
              {Object.entries(s.queues.depths ?? {}).map(([q, n]) => <Badge key={q} value={`${q}: ${n}`} />)}
              {' '}total {s.queues.total ?? 0}
            </p>
          )}
          {s.workers.error ? <p><Badge value={`workers unavailable: ${s.workers.error}`} /></p> : null}
          {!s.workers.error && (s.workers.count ?? 0) === 0 ? <Empty>No live workers reported a heartbeat.</Empty> : null}
          {s.workers.processes?.map((w, i) => (
            <div key={`${w.host}-${i}`} className="panel-row">
              <div>
                <strong>{w.host ?? 'unknown host'}</strong>
                <div className="panel-muted">queues: {w.queues.join(', ') || '—'} · release {w.release ?? '—'} · up {age(w.uptime_seconds).replace(' ago', '')}</div>
              </div>
            </div>
          ))}
          {s.circuits.length ? (
            <p className="panel-muted">
              Circuits: {s.circuits.map((c) => `${scalar(c.name)} ${scalar(c.state)}`).join(' · ')}
            </p>
          ) : null}
        </Card>
      ) : null}

      {s ? (
        <Card title="Backups">
          {!s.backup.configured ? <p><Badge value="not configured" /> No backup status file is configured on this deployment.</p>
            : s.backup.error ? <p><Badge value="status unreadable" /> {s.backup.error}</p>
              : (
                <p>
                  Last success {age(s.backup.last_success_age_seconds)} · <Badge value={s.backup.verified ? 'verified' : 'not verified'} />{' '}
                  <Badge value={s.backup.encrypted ? 'encrypted' : 'not encrypted'} /> · {s.backup.artifacts ?? 0} artifacts
                </p>
              )}
        </Card>
      ) : null}

      <Card title="Firing alerts">
        {alerts.loading && !alerts.data ? <Loading /> : null}
        {alerts.data?.length === 0 ? <Empty>No alerts are firing.</Empty> : null}
        {alerts.data?.map((a) => (
          <div key={a.id} className="panel-row">
            <div>
              <strong>{a.summary || a.rule}</strong> <Badge value={a.severity} />
              {a.acknowledged_at ? <Badge value="acknowledged" /> : null}
              <div className="panel-muted">
                {a.rule} · value {a.value ?? '—'} / threshold {a.threshold ?? '—'} · since {formatDate(a.first_fired_at)} · last seen {formatDate(a.last_seen_at)}
              </div>
            </div>
            {canWrite && !a.acknowledged_at ? (
              <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void ack(a.id)}>Acknowledge</button>
            ) : null}
          </div>
        ))}
      </Card>

      <Card title="Alert rules">
        {rules.loading && !rules.data ? <Loading /> : null}
        {rules.data?.map((rule) => (
          <div key={rule.key} className="panel-row">
            <div>
              <strong>{rule.title}</strong> <Badge value={rule.enabled ? 'enabled' : 'disabled'} /> <Badge value={rule.severity} />
              {rule.overridden ? <Badge value="overridden" /> : null}
              <div className="panel-muted">
                {rule.description} · threshold {rule.threshold} {rule.unit} (default {rule.default_threshold}) · cooldown {rule.cooldown_seconds}s
              </div>
            </div>
            {canWrite ? (
              <div>
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void toggleRule(rule.key, !rule.enabled)}>
                  {rule.enabled ? 'Disable' : 'Enable'}
                </button>
                {rule.overridden ? (
                  <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void resetRule(rule.key)}>Reset</button>
                ) : null}
              </div>
            ) : null}
          </div>
        ))}
      </Card>
    </>
  );
}
