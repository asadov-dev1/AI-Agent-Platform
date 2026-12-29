'use client';

import { useCallback, useEffect, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { ErrorNote, Loading } from '@/components/ui/panel';
import { createSandbox, getSandboxEvents, listSandboxes, terminateSandbox } from '@/lib/api/sandbox';
import type { SandboxEventItem, SandboxItem } from '@/types/api';

interface SandboxPanelProps {
  isOpen: boolean;
  conversationId?: number | null;
  onClose: () => void;
  onSandboxCreated?: (sandboxId: number) => void;
}

const DEFAULT_TIMEOUT_SECONDS = 30;
const DEFAULT_MAX_OUTPUT_BYTES = 1024 * 1024;

function parseJsonObject(raw: string, label: string): Record<string, unknown> {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw || '{}');
  } catch {
    throw new Error(`${label} noto'g'ri JSON.`);
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`${label} JSON obyekt bo'lishi kerak.`);
  }
  return parsed as Record<string, unknown>;
}

function parseFiles(raw: string): Record<string, string> {
  const parsed = parseJsonObject(raw, 'Fayllar');
  const files: Record<string, string> = {};
  for (const [path, value] of Object.entries(parsed)) {
    if (
      path.trim() === '' ||
      path.startsWith('/') ||
      path.includes('\\') ||
      path.split('/').some((part) => part === '..' || part === '' || part === '.')
    ) {
      throw new Error(`Fayl yo'li noto'g'ri: ${path}`);
    }
    if (typeof value !== 'string') {
      throw new Error(`Fayl mazmuni matn bo'lishi kerak: ${path}`);
    }
    files[path] = value;
  }
  return files;
}

function parseEnvironment(raw: string): Record<string, string> {
  const parsed = parseJsonObject(raw, 'Muhit');
  const environment: Record<string, string> = {};
  for (const [key, value] of Object.entries(parsed)) {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) {
      throw new Error(`Muhit o'zgaruvchisi nomi noto'g'ri: ${key}`);
    }
    if (typeof value !== 'string') {
      throw new Error(`Muhit qiymati matn bo'lishi kerak: ${key}`);
    }
    environment[key] = value;
  }
  return environment;
}

export function SandboxPanel({
  isOpen,
  conversationId = null,
  onClose,
  onSandboxCreated,
}: SandboxPanelProps): ReactElement | null {
  const { isAuthenticated, requestAuthenticated } = useAuth();
  const { selectedProjectId } = useWorkspaceProject();

  const [sandboxes, setSandboxes] = useState<SandboxItem[]>([]);
  const [activeSandboxId, setActiveSandboxId] = useState<number | null>(null);
  const [events, setEvents] = useState<SandboxEventItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [command, setCommand] = useState('');
  const [filesText, setFilesText] = useState('{}');
  const [environmentText, setEnvironmentText] = useState('{}');

  const loadSandboxes = useCallback(async () => {
    if (!isOpen || !isAuthenticated || !selectedProjectId) return;
    setLoading(true);
    setError(null);
    try {
      const rows = await listSandboxes(requestAuthenticated, { projectId: selectedProjectId, limit: 50 });
      setSandboxes(rows);
      setActiveSandboxId((current) => {
        if (current !== null && rows.some((s) => s.id === current)) return current;
        return rows.length > 0 ? rows[0].id : null;
      });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Sandboxlarni yuklab bo\'lmadi.');
    } finally {
      setLoading(false);
    }
  }, [isOpen, isAuthenticated, selectedProjectId, requestAuthenticated]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadSandboxes();
  }, [loadSandboxes]);

  const activeSandbox = sandboxes.find((s) => s.id === activeSandboxId) ?? null;

  useEffect(() => {
    if (!isOpen || !isAuthenticated || activeSandboxId === null) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setEvents([]);
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const rows = await getSandboxEvents(requestAuthenticated, activeSandboxId, { afterSequence: 0, limit: 100 });
        if (!cancelled) setEvents(rows);
      } catch {
        if (!cancelled) setEvents([]);
      }
    })();
    return () => { cancelled = true; };
  }, [isOpen, isAuthenticated, activeSandboxId, requestAuthenticated]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setNotice(null);
    if (!selectedProjectId) {
      setError('Avval loyiha tanlang.');
      return;
    }
    if (!command.trim()) {
      setError('Buyruq bo\'sh bo\'lmasligi kerak.');
      return;
    }
    let files: Record<string, string>;
    let environment: Record<string, string>;
    try {
      files = parseFiles(filesText);
      environment = parseEnvironment(environmentText);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Kiritilgan ma\'lumot noto\'g\'ri.');
      return;
    }
    setBusy(true);
    try {
      const created = await createSandbox(requestAuthenticated, {
        runtime: 'python',
        command: command.trim(),
        files,
        environment,
        conversationId,
        timeoutSeconds: DEFAULT_TIMEOUT_SECONDS,
        maxOutputBytes: DEFAULT_MAX_OUTPUT_BYTES,
      }, selectedProjectId);
      setSandboxes((current) => [created, ...current]);
      setActiveSandboxId(created.id);
      setNotice(`Sandbox #${created.id} navbatga qo'yildi.`);
      setCommand('');
      setFilesText('{}');
      setEnvironmentText('{}');
      onSandboxCreated?.(created.id);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Sandbox ishga tushmadi.');
    } finally {
      setBusy(false);
    }
  };

  const terminate = async (sandboxId: number) => {
    setError(null);
    setNotice(null);
    if (typeof window !== 'undefined' && !window.confirm(`Sandbox #${sandboxId} to'xtatilsinmi?`)) return;
    setBusy(true);
    try {
      const terminated = await terminateSandbox(requestAuthenticated, sandboxId);
      setSandboxes((current) => current.map((s) => (s.id === sandboxId ? terminated : s)));
      setNotice(`Sandbox #${sandboxId} to'xtatildi.`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Sandboxni to\'xtatib bo\'lmadi.');
    } finally {
      setBusy(false);
    }
  };

  if (!isOpen) return null;

  return (
    <section className="sandbox-panel" aria-label="Sandbox paneli">
      <div className="sandbox-panel-header">
        <span className="eyebrow">Sandbox</span>
        <button type="button" className="button-quiet" aria-label="Sandbox panelini yopish" onClick={onClose}>
          ×
        </button>
      </div>

      {!isAuthenticated ? (
        <p className="panel-muted">Sandboxdan foydalanish uchun tizimga kiring.</p>
      ) : (
        <>
          <ErrorNote message={error} />
          {notice ? <div className="sa-notice" role="status">{notice}</div> : null}

          <form className="panel-stack" onSubmit={(e) => void submit(e)}>
            <label className="sa-field-label" htmlFor="sandbox-command">Buyruq</label>
            <textarea
              id="sandbox-command"
              className="field-control"
              rows={3}
              value={command}
              onChange={(e) => setCommand(e.target.value)}
              placeholder="python3 main.py"
            />
            <label className="sa-field-label" htmlFor="sandbox-files">Fayllar (JSON)</label>
            <textarea
              id="sandbox-files"
              className="field-control font-mono"
              rows={2}
              value={filesText}
              onChange={(e) => setFilesText(e.target.value)}
              placeholder='{"main.py": "print(1)"}'
            />
            <label className="sa-field-label" htmlFor="sandbox-env">Muhit (JSON)</label>
            <textarea
              id="sandbox-env"
              className="field-control font-mono"
              rows={2}
              value={environmentText}
              onChange={(e) => setEnvironmentText(e.target.value)}
              placeholder='{"MODE": "test"}'
            />
            <div className="panel-row">
              <button type="submit" className="button-primary panel-button-sm" disabled={busy || !selectedProjectId}>
                {busy ? 'Ishga tushirilmoqda…' : 'Ishga tushirish'}
              </button>
            </div>
          </form>

          {loading && sandboxes.length === 0 ? <Loading /> : null}
          {!loading && sandboxes.length === 0 ? (
            <p className="panel-muted">Hali sandbox ishga tushirilmagan.</p>
          ) : null}

          {sandboxes.length > 0 ? (
            <div className="panel-stack">
              {sandboxes.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={`panel-row ${item.id === activeSandboxId ? 'active' : ''}`}
                  onClick={() => setActiveSandboxId(item.id)}
                >
                  <strong aria-label={`Sandbox #${item.id}`}>#{item.id}</strong>
                  <span className="panel-muted">{item.status}</span>
                </button>
              ))}
            </div>
          ) : null}

          {activeSandbox ? (
            <div className="panel-stack">
              <div className="panel-row">
                <strong>Sandbox #{activeSandbox.id}</strong>
                <span className="panel-muted">{activeSandbox.status}</span>
                {activeSandbox.status === 'running' || activeSandbox.status === 'starting' || activeSandbox.status === 'queued' ? (
                  <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void terminate(activeSandbox.id)}>
                    To&apos;xtatish
                  </button>
                ) : null}
              </div>
              {activeSandbox.stdout ? <pre className="sandbox-stdout">{activeSandbox.stdout}</pre> : null}
              {activeSandbox.stderr ? <pre className="sandbox-stderr">{activeSandbox.stderr}</pre> : null}
              {activeSandbox.exit_code !== null ? <p className="panel-muted">Exit code: {activeSandbox.exit_code}</p> : null}
              {events.length > 0 ? (
                <ul aria-label={`Sandbox #${activeSandbox.id} hodisalari`}>
                  {events.map((event) => (
                    <li key={`${event.sandbox_id}-${event.sequence}`}>
                      <code>{event.event_type}</code> <span className="panel-muted">{event.created_at}</span>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
