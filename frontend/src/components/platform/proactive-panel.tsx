'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';
import {
  createGoal, createMonitor, getPreferences, goalAction, listGoals, listMonitors, listPriorities, monitorAction,
  monitorChecks, putPreferences, removeEmail, startEmailVerification, verifyEmail,
  type MonitorCheck, type MonitorKind, type NotificationPreferences, type Severity,
} from '@/lib/api/proactive';
import { useAction, useLoader } from '@/lib/use-loader';

const SEVERITIES: Severity[] = ['info', 'warning', 'critical'];

function toMinute(hhmm: string): number {
  const [h, m] = hhmm.split(':').map(Number);
  return (h || 0) * 60 + (m || 0);
}
function toHHMM(minute: number): string {
  return `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;
}

export function ProactivePanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const priorities = useLoader((req) => listPriorities(req), [], 60000);
  const monitors = useLoader((req) => listMonitors(req), [], 30000);
  const goals = useLoader((req) => listGoals(req), [], 30000);

  return (
    <PanelPage
      title="Proactive"
      description="Monitors that watch pages, APIs and research topics; recurring goals that start approval-gated runs; and how you are notified."
    >
      <ErrorNote message={error ?? priorities.error ?? monitors.error ?? goals.error} />

      <Card title="Recommended next">
        {priorities.loading && !priorities.data ? <Loading /> : null}
        {priorities.data?.length === 0 ? <Empty>No active goals to prioritise.</Empty> : null}
        {priorities.data?.slice(0, 5).map((p) => (
          <div key={p.goal.id} className="panel-row">
            <div>
              <strong>{p.goal.title}</strong> <Badge value={`score ${Math.round(p.score)}`} />
              <div className="panel-muted">{p.reasons.join(' · ') || 'on track'} · {p.goal.progress}% done</div>
            </div>
          </div>
        ))}
      </Card>

      <MonitorsCard monitors={monitors} busy={busy} act={act} r={r} />
      <GoalsCard goals={goals} busy={busy} act={act} r={r} onChange={() => void priorities.reload()} />
      <PreferencesCard busy={busy} act={act} r={r} />
    </PanelPage>
  );
}

type Act = ReturnType<typeof useAction>['act'];
type Req = ReturnType<typeof useAuth>['requestAuthenticated'];

function MonitorsCard({ monitors, busy, act, r }: {
  monitors: ReturnType<typeof useLoader<Awaited<ReturnType<typeof listMonitors>>>>; busy: boolean; act: Act; r: Req;
}): ReactElement {
  const [name, setName] = useState('');
  const [kind, setKind] = useState<MonitorKind>('web');
  const [target, setTarget] = useState('');
  const [interval, setInterval] = useState(60);
  const [keywords, setKeywords] = useState('');
  const [history, setHistory] = useState<{ id: number; checks: MonitorCheck[] } | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const kw = keywords.split(',').map((k) => k.trim()).filter(Boolean);
    const ok = await act(() => createMonitor(r, {
      name, kind, target, interval_minutes: interval, config: kw.length ? { keywords: kw } : undefined,
    }));
    if (ok) { setName(''); setTarget(''); setKeywords(''); await monitors.reload(); }
  };
  const run = async (id: number, action: 'pause' | 'resume' | 'cancel' | 'check') => {
    if (await act(() => monitorAction(r, id, action))) await monitors.reload();
  };
  const showHistory = async (id: number) => {
    if (history?.id === id) { setHistory(null); return; }
    await act(async () => setHistory({ id, checks: await monitorChecks(r, id) }));
  };

  return (
    <Card title="Monitors">
      <form onSubmit={(e) => void submit(e)} className="panel-form" aria-label="New monitor">
        <label>Name <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={120} /></label>
        <label>Kind
          <select value={kind} onChange={(e) => setKind(e.target.value as MonitorKind)}>
            <option value="web">Web page</option><option value="api">JSON API</option><option value="research">Research topic</option>
          </select>
        </label>
        <label>{kind === 'research' ? 'Topic' : 'https:// URL'}
          <input value={target} onChange={(e) => setTarget(e.target.value)} required minLength={3} maxLength={2000} />
        </label>
        <label>Every (minutes)
          <input type="number" min={5} max={43200} value={interval} onChange={(e) => setInterval(Number(e.target.value))} />
        </label>
        <label>Alert keywords (comma-separated, optional)
          <input value={keywords} onChange={(e) => setKeywords(e.target.value)} />
        </label>
        <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Add monitor</button>
      </form>
      {monitors.loading && !monitors.data ? <Loading /> : null}
      {monitors.data?.length === 0 ? <Empty>No monitors yet.</Empty> : null}
      {monitors.data?.map((m) => (
        <div key={m.id}>
          <div className="panel-row">
            <div>
              <strong>{m.name}</strong> <Badge value={m.status} /> <Badge value={m.kind} />
              {m.consecutive_failures > 0 ? <Badge value={`${m.consecutive_failures} failures`} /> : null}
              <div className="panel-muted">
                {m.target} · every {m.interval_minutes} min · last checked {formatDate(m.last_checked_at)} · last change {formatDate(m.last_changed_at)}
              </div>
            </div>
            <div>
              {m.status === 'active' ? (
                <>
                  <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(m.id, 'check')}>Check now</button>
                  <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(m.id, 'pause')}>Pause</button>
                </>
              ) : null}
              {m.status === 'paused' ? (
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(m.id, 'resume')}>Resume</button>
              ) : null}
              <button type="button" className="button-quiet panel-button-sm" onClick={() => void showHistory(m.id)}>
                {history?.id === m.id ? 'Hide history' : 'History'}
              </button>
              {m.status !== 'cancelled' ? (
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(m.id, 'cancel')}>Delete</button>
              ) : null}
            </div>
          </div>
          {history?.id === m.id ? (
            <ul className="panel-muted" aria-label={`Check history for ${m.name}`}>
              {history.checks.length === 0 ? <li>No checks yet.</li> : null}
              {history.checks.map((c) => (
                <li key={c.id}>
                  {formatDate(c.created_at)} · {c.ok ? (c.triggered ? `triggered (${c.severity})` : 'no meaningful change') : `failed: ${c.error ?? ''}`}
                  {c.summary ? ` — ${c.summary}` : ''}{c.notified ? ' · notified' : ''}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ))}
    </Card>
  );
}

function GoalsCard({ goals, busy, act, r, onChange }: {
  goals: ReturnType<typeof useLoader<Awaited<ReturnType<typeof listGoals>>>>; busy: boolean; act: Act; r: Req; onChange: () => void;
}): ReactElement {
  const [title, setTitle] = useState('');
  const [importance, setImportance] = useState(3);
  const [deadline, setDeadline] = useState('');
  const [recurring, setRecurring] = useState(false);
  const [interval, setInterval] = useState(1440);
  const [prompt, setPrompt] = useState('');

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const ok = await act(() => createGoal(r, {
      title, importance,
      deadline_at: deadline ? new Date(deadline).toISOString() : null,
      interval_minutes: recurring ? interval : null,
      run_prompt: recurring ? prompt : null,
    }));
    if (ok) { setTitle(''); setPrompt(''); setDeadline(''); await goals.reload(); onChange(); }
  };
  const run = async (id: number, action: 'pause' | 'resume' | 'cancel') => {
    if (await act(() => goalAction(r, id, action))) { await goals.reload(); onChange(); }
  };

  return (
    <Card title="Goals and recurring runs">
      <form onSubmit={(e) => void submit(e)} className="panel-form" aria-label="New goal">
        <label>Title <input value={title} onChange={(e) => setTitle(e.target.value)} required minLength={3} maxLength={200} /></label>
        <label>Importance
          <select value={importance} onChange={(e) => setImportance(Number(e.target.value))}>
            {[1, 2, 3, 4, 5].map((i) => <option key={i} value={i}>{i}</option>)}
          </select>
        </label>
        <label>Deadline <input type="datetime-local" value={deadline} onChange={(e) => setDeadline(e.target.value)} /></label>
        <label><input type="checkbox" checked={recurring} onChange={(e) => setRecurring(e.target.checked)} /> Run automatically on a schedule</label>
        {recurring ? (
          <>
            <label>Every (minutes) <input type="number" min={15} max={129600} value={interval} onChange={(e) => setInterval(Number(e.target.value))} /></label>
            <label>What the run should do
              <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} required minLength={8} maxLength={4000} />
            </label>
            <p className="panel-muted">Each scheduled run waits for your plan approval before it acts.</p>
          </>
        ) : null}
        <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Add goal</button>
      </form>
      {goals.loading && !goals.data ? <Loading /> : null}
      {goals.data?.length === 0 ? <Empty>No goals yet.</Empty> : null}
      {goals.data?.map((g) => (
        <div key={g.id} className="panel-row">
          <div>
            <strong>{g.title}</strong> <Badge value={g.status} /> {g.interval_minutes ? <Badge value={`every ${g.interval_minutes} min`} /> : null}
            <div className="panel-muted">
              {g.progress}% · importance {g.importance}{g.deadline_at ? ` · due ${formatDate(g.deadline_at)}` : ''}
              {g.interval_minutes ? ` · ${g.run_count} runs · next ${formatDate(g.next_run_at)}` : ''}
              {g.last_run_id ? ` · last run #${g.last_run_id}` : ''}
            </div>
          </div>
          <div>
            {g.status === 'active' ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(g.id, 'pause')}>Pause</button> : null}
            {g.status === 'paused' ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(g.id, 'resume')}>Resume</button> : null}
            {g.status === 'active' || g.status === 'paused'
              ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void run(g.id, 'cancel')}>Cancel</button> : null}
          </div>
        </div>
      ))}
    </Card>
  );
}

function PreferencesCard({ busy, act, r }: { busy: boolean; act: Act; r: Req }): ReactElement {
  const prefs = useLoader((req) => getPreferences(req), []);
  // Local edits over the loaded value; null = untouched (shows the server copy).
  const [edited, setDraft] = useState<NotificationPreferences | null>(null);
  const [address, setAddress] = useState('');
  const [code, setCode] = useState('');
  const [notice, setNotice] = useState<string | null>(null);

  const draft = edited ?? prefs.data;
  if (!draft) return <Card title="Notification preferences">{prefs.error ? <ErrorNote message={prefs.error} /> : <Loading />}</Card>;

  const set = <K extends keyof NotificationPreferences>(k: K, v: NotificationPreferences[K]) =>
    setDraft({ ...draft, [k]: v });
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setNotice(null);
    let saved: NotificationPreferences | null = null;
    if (await act(async () => { saved = await putPreferences(r, draft); })) { setDraft(saved); setNotice('Preferences saved.'); }
  };
  const apply = async (fn: () => Promise<NotificationPreferences>, msg: string) => {
    setNotice(null);
    let next: NotificationPreferences | null = null;
    if (await act(async () => { next = await fn(); })) { setDraft(next); setNotice(msg); setCode(''); }
  };

  return (
    <Card title="Notification preferences">
      {notice ? <p role="status">{notice}</p> : null}
      <form onSubmit={(e) => void save(e)} className="panel-form" aria-label="Notification preferences">
        <label><input type="checkbox" checked={draft.in_app_enabled} onChange={(e) => set('in_app_enabled', e.target.checked)} /> Proactive notifications</label>
        <label>Minimum severity
          <select value={draft.min_severity} onChange={(e) => set('min_severity', e.target.value as Severity)}>
            {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label>Time zone (IANA) <input value={draft.timezone} onChange={(e) => set('timezone', e.target.value)} /></label>
        <label><input type="checkbox" checked={draft.quiet_enabled} onChange={(e) => set('quiet_enabled', e.target.checked)} /> Quiet hours</label>
        {draft.quiet_enabled ? (
          <>
            <label>From <input type="time" value={toHHMM(draft.quiet_start_minute)} onChange={(e) => set('quiet_start_minute', toMinute(e.target.value))} /></label>
            <label>Until <input type="time" value={toHHMM(draft.quiet_end_minute)} onChange={(e) => set('quiet_end_minute', toMinute(e.target.value))} /></label>
            <label><input type="checkbox" checked={draft.critical_bypass_quiet} onChange={(e) => set('critical_bypass_quiet', e.target.checked)} /> Critical alerts bypass quiet hours</label>
          </>
        ) : null}
        <label>At most per hour <input type="number" min={1} max={500} value={draft.max_per_hour} onChange={(e) => set('max_per_hour', Number(e.target.value))} /></label>
        {draft.email_available ? (
          <>
            <label>
              <input type="checkbox" checked={draft.email_enabled} disabled={!draft.email_verified}
                onChange={(e) => set('email_enabled', e.target.checked)} /> Also send by email
            </label>
            <label>Email minimum severity
              <select value={draft.email_min_severity} onChange={(e) => set('email_min_severity', e.target.value as Severity)}>
                {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </label>
          </>
        ) : null}
        <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Save preferences</button>
      </form>

      {draft.email_available ? (
        <div aria-label="Notification email address">
          <h3>Email address</h3>
          {draft.email_address ? (
            <p>
              {draft.email_address} <Badge value={draft.email_verified ? 'verified' : 'not verified'} />{' '}
              <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                onClick={() => void apply(() => removeEmail(r), 'Email address removed.')}>Remove</button>
            </p>
          ) : null}
          <form className="panel-form" onSubmit={(e) => { e.preventDefault(); void apply(() => startEmailVerification(r, address), 'Verification code sent.'); }}>
            <label>{draft.email_address ? 'Change address' : 'Address'}
              <input type="email" value={address} onChange={(e) => setAddress(e.target.value)} required maxLength={254} />
            </label>
            <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Send code</button>
          </form>
          {draft.email_address && !draft.email_verified ? (
            <form className="panel-form" onSubmit={(e) => { e.preventDefault(); void apply(() => verifyEmail(r, code), 'Email verified.'); }}>
              <label>6-digit code
                <input inputMode="numeric" pattern="[0-9]{6}" value={code} onChange={(e) => setCode(e.target.value)} required />
              </label>
              <button type="submit" className="button-secondary panel-button-sm" disabled={busy}>Verify</button>
            </form>
          ) : null}
        </div>
      ) : <p className="panel-muted">Email delivery is not configured on this server.</p>}
    </Card>
  );
}
