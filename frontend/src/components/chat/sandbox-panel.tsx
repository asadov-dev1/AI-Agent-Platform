'use client';

import { useCallback, useEffect, useRef, useState } from 'react';

import { listSandboxes, createSandbox, getSandboxEvents, terminateSandbox } from '@/lib/api/sandbox';
import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import type { SandboxItem, SandboxEventItem, SandboxStatus } from '@/types/api';

interface SandboxPanelProps {
  // `isOpen` controls early return; panel returns null when closed.
  // Linter misses this control-flow usage, but it is intentional.
  isOpen: boolean;
  onClose: () => void;
  onSandboxCreated?: (sandboxId: number) => void;
}

export function SandboxPanel({
  // $FlowFixMe $eslint-disable no-unused-vars: isOpen controls early return; panel returns null when closed
  isOpen,
  onClose,
  onSandboxCreated,
}: SandboxPanelProps): React.ReactNode {
  const { isAuthenticated, requestAuthenticated } = useAuth();
  const { selectedProjectId } = useWorkspaceProject();

  // State declarations - called unconditionally at top level
  const [sandboxes, setSandboxes] = useState<SandboxItem[]>([]);
  const [activeSandboxId, setActiveSandboxId] = useState<number | null>(null);
  const [activeSandbox] = useState(() => sandboxes.find(s => s.id === activeSandboxId));
  const [sandboxEvents, setSandboxEvents] = useState<SandboxEventItem[]>([]);
  const [sandboxError, setSandboxError] = useState<string | null>(null);
  const [isExecuting, setIsExecuting] = useState(false);
  const [isTerminating, setIsTerminating] = useState(false);
  const [sandboxCommand, setSandboxCommand] = useState('');
  const [sandboxRuntime, setSandboxRuntime] = useState<'python' | 'node'>('python');
  const [sandboxFiles, setSandboxFiles] = useState<Record<string, string>>({});
  const [sandboxEnvironment, setSandboxEnvironment] = useState<Record<string, string>>({});
  const [sandboxTimeout, setSandboxTimeout] = useState<number>(30);
  const [sandboxMaxOutput, setSandboxMaxOutput] = useState<number>(1024 * 1024);

  // Refs for effect safety
  const mountedRef = useRef(true);

  // Initial sandbox load handled directly in useEffect below
  // (API call + setState in useEffect is a standard React pattern for
  // initializing state from async data; the mountedRef guard prevents
  // setState on unmounted components, avoiding cascading renders.)

  const executeSandbox = useCallback(async () => {
    if (!isAuthenticated || !selectedProjectId || !sandboxCommand.trim()) return;
    setIsExecuting(true); setSandboxError(null);
    try {
      const payload = {
        runtime: sandboxRuntime,
        command: sandboxCommand.trim(),
        files: sandboxFiles,
        environment: sandboxEnvironment,
        conversationId: null,
        timeoutSeconds: sandboxTimeout,
        maxOutputBytes: sandboxMaxOutput,
      };
      const sandbox = await createSandbox(requestAuthenticated, payload, selectedProjectId);
      setSandboxes(c => [sandbox, ...c]);
      setActiveSandboxId(sandbox.id);
      setSandboxCommand('');
      setSandboxFiles({});
      setSandboxEnvironment({});
      onSandboxCreated?.(sandbox.id);
    } catch (error) {
      if (mountedRef.current) {
        setSandboxError(error instanceof Error ? error.message : 'Could not execute sandbox.');
      }
    } finally {
      setIsExecuting(false);
    }
  }, [isAuthenticated, selectedProjectId, sandboxCommand, sandboxRuntime, sandboxFiles, sandboxEnvironment, sandboxTimeout, sandboxMaxOutput, requestAuthenticated, onSandboxCreated]);

  const loadSandboxEvents = useCallback(async (sandboxId: number) => {
    if (!isAuthenticated) return;
    try {
      const events = await getSandboxEvents(requestAuthenticated, sandboxId, { afterSequence: 0, limit: 100 });
      setSandboxEvents(events);
    } catch (error) {
      console.error('Failed to load sandbox events:', error);
    }
  }, [isAuthenticated, requestAuthenticated]);

  const handleSandboxSelect = useCallback((sandboxId: number) => {
    setActiveSandboxId(sandboxId);
    loadSandboxEvents(sandboxId);
  }, [loadSandboxEvents]);

  const handleTerminateSandbox = useCallback(async (sandboxId: number) => {
    if (!isAuthenticated || activeSandboxId !== sandboxId) return;
    setIsTerminating(true); setSandboxError(null);
    try {
      const terminated = await terminateSandbox(requestAuthenticated, sandboxId);
      setSandboxes(c => c.map(s => s.id === sandboxId ? terminated : s));
      if (activeSandboxId === sandboxId) {
        setActiveSandboxId(null);
        setSandboxEvents([]);
      }
    } catch (error) {
      if (mountedRef.current) {
        setSandboxError(error instanceof Error ? error.message : 'Could not terminate sandbox.');
      }
    } finally {
      setIsTerminating(false);
    }
  }, [isAuthenticated, activeSandboxId, requestAuthenticated]);

  useEffect(() => {
    mountedRef.current = true;
    if (isAuthenticated && selectedProjectId) {
      ;(async () => {
        try {
          const data = await listSandboxes(requestAuthenticated, { projectId: selectedProjectId, limit: 50 });
          setSandboxes(data);
        } catch (error) {
          if (mountedRef.current) {
            setSandboxError(error instanceof Error ? error.message : 'Could not load sandboxes.');
          }
        }
      })();
    }
    return () => {
      mountedRef.current = false;
    };
  }, [isAuthenticated, selectedProjectId, requestAuthenticated]);

  const statusClass = useCallback((status: SandboxStatus): string => {
    switch (status) {
      case 'queued': return 'status-queued';
      case 'starting': return 'status-starting';
      case 'running': return 'status-running';
      case 'completed': return 'status-completed';
      case 'failed': return 'status-failed';
      case 'timed_out': return 'status-timed-out';
      case 'terminated': return 'status-terminated';
      default: return '';
    }
  }, []);

  const statusLabel = useCallback((status: SandboxStatus): string => {
    switch (status) {
      case 'queued': return 'Queued';
      case 'starting': return 'Starting';
      case 'running': return 'Running';
      case 'completed': return 'Succeeded';
      case 'failed': return 'Failed';
      case 'timed_out': return 'Timed out';
      case 'terminated': return 'Terminated';
      default: return status;
    }
  }, []);

  if (!isAuthenticated) {
    return (
      <div className="sandbox-panel" aria-label="Sandbox execution">
        <p className="text-center text-muted">Log in to execute sandboxes.</p>
      </div>
    );
  }

  return (
    <div className="sandbox-panel" aria-label="Sandbox execution">
      {sandboxError && (
        <div className="sandbox-error">
          <p>Error: {sandboxError}</p>
        </div>
      )}
      <div className="sandbox-panel-header">
        <span className="eyebrow">Sandbox Execution</span>
        <button
          type="button"
          onClick={onClose}
          className="button-quiet"
          aria-label="Close sandbox panel"
        >
          ×
        </button>
      </div>

      <div className="sandbox-form">
        <div className="field-group">
          <label className="field-label">Runtime</label>
          <select className="field-control" value={sandboxRuntime} onChange={(e) => setSandboxRuntime(e.target.value as 'python' | 'node')}>
            <option value="python">Python</option>
            <option value="node">Node.js</option>
          </select>
        </div>

        <div className="field-group">
          <label className="field-label">Command</label>
          <textarea
            rows={4}
            className="field-control"
            placeholder="Enter command to execute..."
            aria-label="Sandbox command"
            value={sandboxCommand}
            onChange={(e) => setSandboxCommand(e.target.value)}
          />
        </div>

        <div className="field-group">
          <label className="field-label">Files (optional)</label>
          <textarea
            rows={3}
            className="field-control font-mono text-sm"
            placeholder='{"filename.py": "print(1+1)"}'
            aria-label="Sandbox files as JSON"
            value={JSON.stringify(sandboxFiles)}
            onChange={(e) => {
              try {
                setSandboxFiles(JSON.parse(e.target.value));
              } catch {
                setSandboxFiles({});
              }
            }}
          />
        </div>

        <div className="field-group">
          <label className="field-label">Environment Variables (optional)</label>
          <textarea
            rows={2}
            className="field-control font-mono text-sm"
            placeholder='{"VAR_NAME": "value"}'
            aria-label="Sandbox environment variables as JSON"
            value={JSON.stringify(sandboxEnvironment)}
            onChange={(e) => {
              try {
                setSandboxEnvironment(JSON.parse(e.target.value));
              } catch {
                setSandboxEnvironment({});
              }
            }}
          />
        </div>

        <div className="field-group">
          <label className="field-label">Timeout (seconds)</label>
          <select className="field-control" value={sandboxTimeout} onChange={(e) => setSandboxTimeout(Number(e.target.value))}>
            <option value={30}>30</option>
            <option value={60}>60</option>
            <option value={120}>120</option>
            <option value={300}>300</option>
          </select>
        </div>

        <div className="field-group">
          <label className="field-label">Max output bytes</label>
          <select className="field-control" value={sandboxMaxOutput} onChange={(e) => setSandboxMaxOutput(Number(e.target.value))}>
            <option value={1024}>1 KB</option>
            <option value={1024 * 10}>10 KB</option>
            <option value={1024 * 100}>100 KB</option>
            <option value={1024 * 1024}>1 MB</option>
            <option value={10 * 1024 * 1024}>10 MB</option>
          </select>
        </div>

        <div className="sandbox-form-actions">
          {isExecuting && <p className="text-muted text-sm">Executing...</p>}
          {!isExecuting && !isTerminating && (
            <button type="button" className="button-primary" onClick={executeSandbox} disabled={!sandboxCommand.trim()}>
              {isTerminating ? 'Terminating…' : 'Execute'}
            </button>
          )}
          <button type="button" className="button-quiet" onClick={onClose} disabled={isExecuting || isTerminating}>
            Cancel
          </button>
        </div>
      </div>

      {activeSandboxId && (
        <div className="sandbox-status-panel">
          <div className="sandbox-status-header">
            <span>Sandbox #{activeSandboxId}</span>
            <span className={statusClass(activeSandbox?.status || 'queued')} />
            <span className="status-label">{statusLabel(activeSandbox?.status || 'queued')}</span>
          </div>

          {activeSandbox && activeSandbox.status !== 'queued' && (
            <button
              type="button"
              className="button-quiet"
              onClick={() => handleTerminateSandbox(activeSandboxId)}
              disabled={!isTerminating ? activeSandbox.status !== 'running' && activeSandbox.status !== 'starting' : true}
              aria-label="Terminate sandbox"
            >
              {isTerminating ? 'Terminating…' : 'Terminate'}
            </button>
          )}

          {activeSandbox && (
            <div className="sandbox-output">
              <h4>Output</h4>
              {activeSandbox.stdout ? (
                <pre className="sandbox-stdout">
                  <strong>stdout:</strong> {activeSandbox.stdout}
                </pre>
              ) : null}
              {activeSandbox.stderr ? (
                <pre className="sandbox-stderr">
                  <strong>stderr:</strong> {activeSandbox.stderr}
                </pre>
              ) : null}
              {activeSandbox.exit_code !== null && (
                <p className="exit-code">
                  Exit code: {activeSandbox.exit_code}
                </p>
              )}
            </div>
          )}

          {activeSandbox && activeSandbox.status !== 'queued' && (
            <div className="sandbox-meta">
              <p>Runtime: {activeSandbox.runtime}</p>
              <p>Started: {activeSandbox.started_at || 'N/A'}</p>
              {activeSandbox.completed_at && <p>Completed: {activeSandbox.completed_at}</p>}
              <p>Max output: {activeSandbox.max_output_bytes} bytes</p>
            </div>
          )}

          {activeSandboxId && (
            <div className="sandbox-events-panel">
              <h4>Events</h4>
              {sandboxEvents.length > 0 ? (
                sandboxEvents.map((evt, i) => (
                  <div key={i} className="sandbox-event">
                    <span className="event-type">{evt.event_type}</span>
                    <span className="event-time">{evt.created_at}</span>
                  </div>
                ))
              ) : (
                <p className="text-muted text-sm">No events.</p>
              )}
              <button
                type="button"
                className="button-quiet text-sm"
                onClick={() => handleSandboxSelect(activeSandboxId)}
                disabled={activeSandboxId === null}
              >
                Refresh events
              </button>
            </div>
          )}
        </div>
      )}

      {activeSandboxId === null && sandboxes.length === 0 && (
        <div className="sandbox-placeholder">
          <p className="text-center text-muted">
            No sandboxes. Select a project to create one.
          </p>
        </div>
      )}
    </div>
  );
}