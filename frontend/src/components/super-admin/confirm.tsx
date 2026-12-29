'use client';

import { useEffect, useRef, useState, type ReactElement, type ReactNode } from 'react';

export interface ConfirmRequest {
  title: string;
  body: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  /** When set, the user must type this exact text to enable confirmation. */
  typeToConfirm?: string;
  withReason?: boolean;
  /** Minimum number of non-whitespace characters required in the reason. */
  reasonMinLength?: number;
  onConfirm: (reason: string) => Promise<void> | void;
}

/** Modal confirmation for destructive or high-impact actions. */
export function ConfirmDialog({ request, onClose }: { request: ConfirmRequest | null; onClose: () => void }): ReactElement | null {
  const ref = useRef<HTMLDialogElement>(null);
  const [typed, setTyped] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (request && !dialog.open) { setTyped(''); setReason(''); dialog.showModal(); }
    if (!request && dialog.open) dialog.close();
  }, [request]);
  if (!request) return <dialog ref={ref} />;
  const reasonTooShort = request.withReason === true
    && reason.trim().length < (request.reasonMinLength ?? 0);
  const blocked = (request.typeToConfirm !== undefined && typed !== request.typeToConfirm) || reasonTooShort;
  const confirm = async () => {
    setBusy(true);
    try { await request.onConfirm(reason); onClose(); } finally { setBusy(false); }
  };
  return (
    <dialog ref={ref} className="sa-dialog" aria-labelledby="sa-dialog-title" onClose={onClose}>
      <h2 id="sa-dialog-title" className="panel-card-title">{request.title}</h2>
      <div className="panel-muted">{request.body}</div>
      {request.withReason ? <label className="field-label">Reason (recorded in the audit log)<input className="field-control" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} /></label> : null}
      {request.typeToConfirm !== undefined ? (
        <label className="field-label">Type <strong>{request.typeToConfirm}</strong> to confirm<input className="field-control" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" /></label>
      ) : null}
      <div className="panel-row" style={{ justifyContent: 'flex-end' }}>
        <button type="button" className="button-secondary" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="button" className={request.danger ? 'button-primary sa-danger' : 'button-primary'} onClick={() => void confirm()} disabled={busy || blocked}>{busy ? 'Working…' : request.confirmLabel}</button>
      </div>
    </dialog>
  );
}
