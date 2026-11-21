import type { KeyboardEvent, ReactElement, ReactNode } from 'react';

export function PanelPage({ title, description, actions, children }: {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
}): ReactElement {
  return (
    <section className="panel-page" aria-labelledby="panel-title">
      <header className="panel-heading">
        <div>
          <h1 id="panel-title" className="panel-title">{title}</h1>
          {description ? <p className="panel-description">{description}</p> : null}
        </div>
        {actions ? <div className="panel-actions">{actions}</div> : null}
      </header>
      {children}
    </section>
  );
}

export function Card({ title, children, actions }: { title?: string; children: ReactNode; actions?: ReactNode }): ReactElement {
  return (
    <div className="panel-card">
      {title || actions ? (
        <div className="panel-card-head">
          {title ? <h2 className="panel-card-title">{title}</h2> : <span />}
          {actions}
        </div>
      ) : null}
      {children}
    </div>
  );
}

export function ErrorNote({ message }: { message: string | null }): ReactElement | null {
  return message ? <div className="state-error" role="alert">{message}</div> : null;
}

export function Loading({ what = 'Loading…' }: { what?: string }): ReactElement {
  return <div className="loading-state" role="status">{what}</div>;
}

export function Empty({ children }: { children: ReactNode }): ReactElement {
  return <div className="empty-state">{children}</div>;
}

const TONES: Record<string, string> = {
  completed: 'ok', ready: 'ok', verified: 'ok', approved: 'ok', success: 'ok', installed: 'ok',
  failed: 'bad', contradicted: 'bad', unsupported: 'bad', rejected: 'bad', denied: 'bad', failure: 'bad', expired: 'bad',
  running: 'warn', processing: 'warn', queued: 'warn', pending: 'warn', uploaded: 'warn',
  planned: 'warn', paused: 'warn', single_source: 'warn', outdated: 'warn',
  blocked: 'bad', awaiting_approval: 'warn', active: 'warn', critical: 'bad', warning: 'warn',
};

export function Badge({ value }: { value: string }): ReactElement {
  return <span className={`badge badge-${TONES[value] ?? 'neutral'}`}>{value}</span>;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatDate(value: string | null): string {
  return value ? new Date(value).toLocaleString() : '—';
}

/**
 * Keyboard support for any `role="tablist"`: Left/Right (and Up/Down),
 * Home and End move focus between its tabs and activate the focused tab.
 */
export function tabListKeys(event: KeyboardEvent<HTMLElement>): void {
  const keys = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'];
  if (!keys.includes(event.key)) return;
  const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]:not([disabled])'));
  const current = tabs.indexOf(document.activeElement as HTMLElement);
  if (current < 0 || tabs.length === 0) return;
  event.preventDefault();
  let next = current;
  if (event.key === 'Home') next = 0;
  else if (event.key === 'End') next = tabs.length - 1;
  else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = (current - 1 + tabs.length) % tabs.length;
  else next = (current + 1) % tabs.length;
  tabs[next].focus();
  tabs[next].click();
}
