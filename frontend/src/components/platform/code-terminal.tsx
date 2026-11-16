'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Empty, ErrorNote, Loading, formatDate } from '@/components/ui/panel';
import { listCommands, runCommand } from '@/lib/api/code';
import { useAction, useLoader } from '@/lib/use-loader';
import type { CodeCommand, RunProfile } from '@/types/code';

const PROFILES: { value: RunProfile; label: string; pathLabel: string | null }[] = [
  { value: 'python_unittest', label: 'Python unittest discovery', pathLabel: 'Test directory (optional)' },
  { value: 'python_compile', label: 'Python syntax check (all .py files)', pathLabel: null },
  { value: 'python_script', label: 'Run a Python script', pathLabel: 'Script path' },
  { value: 'node_script', label: 'Run a Node script', pathLabel: 'Script path' },
  { value: 'node_syntax', label: 'Node syntax check', pathLabel: 'Script path' },
];
const FINISHED = new Set(['completed', 'failed', 'timed_out', 'terminated']);

function Output({ command }: { command: CodeCommand }): ReactElement {
  const done = command.status !== null && FINISHED.has(command.status);
  return (
    <details open={command.requested_by === 'user' || undefined}>
      <summary>
        <code>{command.description}</code> <Badge value={command.status ?? 'queued'} />
        {done ? <span className="panel-muted"> exit {command.exit_code ?? '?'}</span> : null}
        <span className="panel-muted"> · {command.requested_by === 'agent' ? 'run by an agent' : 'run by you'} · {formatDate(command.created_at)}</span>
      </summary>
      {done ? (
        <pre className="terminal-output" aria-label={`Output of ${command.description}`}>
          {command.stdout || ''}{command.stderr ? `\n[stderr]\n${command.stderr}` : ''}{!command.stdout && !command.stderr ? '(no output)' : ''}
        </pre>
      ) : <div className="panel-muted" role="status">Running in the sandbox…</div>}
    </details>
  );
}

/** Runs approved profiles in the offline sandbox and shows their output. */
export function TerminalPanel({ taskId, editable, refreshKey }: { taskId: number; editable: boolean; refreshKey: number }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [profile, setProfile] = useState<RunProfile>('python_unittest');
  const [path, setPath] = useState('');
  const [live, setLive] = useState(false);
  const { busy, act } = useAction(setError);
  const commands = useLoader(async (req) => {
    const rows = await listCommands(req, taskId);
    setLive(rows.some((c) => c.status === null || !FINISHED.has(c.status)));
    return rows;
  }, [taskId, refreshKey], live ? 2000 : 6000);
  const spec = PROFILES.find((p) => p.value === profile) ?? PROFILES[0];

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    const params: Record<string, unknown> = {};
    if (spec.pathLabel && path.trim()) params.path = path.trim();
    if (await act(() => runCommand(r, taskId, profile, params))) { setLive(true); await commands.reload(); }
  };

  return (
    <div className="panel-stack">
      <form className="panel-row" onSubmit={(e) => void submit(e)}>
        <label className="field-label" htmlFor="run-profile">Command</label>
        <select id="run-profile" className="field-control" value={profile} onChange={(e) => setProfile(e.target.value as RunProfile)}>
          {PROFILES.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
        </select>
        {spec.pathLabel ? (
          <>
            <label className="field-label" htmlFor="run-path">{spec.pathLabel}</label>
            <input id="run-path" className="field-control" maxLength={400} value={path} required={profile !== 'python_unittest'} onChange={(e) => setPath(e.target.value)} />
          </>
        ) : null}
        <button type="submit" className="button-primary panel-button-sm" disabled={busy || !editable}>Run in sandbox</button>
      </form>
      <div className="panel-muted">Runs on a snapshot of this task&apos;s files in an offline, non-root, confined container. No network, no package installs, no shell — only the approved commands above.</div>
      <ErrorNote message={error ?? commands.error} />
      {commands.loading && !commands.data ? <Loading /> : null}
      {commands.data && commands.data.length === 0 ? <Empty>No commands have been run yet.</Empty> : null}
      <ul className="panel-stack" aria-label="Command history">
        {(commands.data ?? []).map((c) => <li key={c.id}><Output command={c} /></li>)}
      </ul>
    </div>
  );
}
