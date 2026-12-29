'use client';

import { useState, type ReactElement } from 'react';

import Link from 'next/link';

import { decideApproval, listApprovals, listNotifications, markAllNotificationsRead, markNotificationRead } from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';

export function NotificationsPanel(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [actionError, setActionError] = useState<string | null>(null);
  const notifications = useLoader((r) => listNotifications(r), [], 15000);
  const approvals = useLoader((r) => listApprovals(r, 'pending'), [], 4000);
  const { busy, act } = useAction(setActionError);

  const decide = async (id: number, decision: 'approve' | 'reject') => {
    setActionError(null);
    if (await act(() => decideApproval(requestAuthenticated, id, decision))) {
      await approvals.reload();
      await notifications.reload();
    }
  };
  const read = async (id: number) => {
    if (await act(() => markNotificationRead(requestAuthenticated, id))) await notifications.reload();
  };
  const readAll = async () => {
    if (await act(() => markAllNotificationsRead(requestAuthenticated))) await notifications.reload();
  };

  return (
    <PanelPage
      title="Notifications"
      description="Approvals waiting for you, and the outcome of files, workflows, evaluations and reviews."
      actions={<button type="button" className="button-secondary panel-button-sm" onClick={() => void readAll()} disabled={busy}>Barchasini o&apos;qilgan deb belgilash</button>}
    >
      <ErrorNote message={actionError ?? notifications.error ?? approvals.error} />

      <Card title="Pending approvals">
        {approvals.loading && !approvals.data ? <Loading /> : null}
        {approvals.data && approvals.data.length === 0 ? <Empty>Nothing is waiting for your approval.</Empty> : null}
        {approvals.data?.map((a) => (
          <div key={a.id} className="panel-stack">
            <div className="panel-row">
              <strong>{a.tool_id}</strong>
              <Badge value="pending" />
              <span className="panel-muted">risk: {a.risk_level} · expires {formatDate(a.expires_at)}</span>
            </div>
            <pre className="panel-pre">{JSON.stringify(a.arguments, null, 2)}</pre>
            <div className="approval-actions">
              <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void decide(a.id, 'approve')}>Approve</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void decide(a.id, 'reject')}>Reject</button>
            </div>
          </div>
        ))}
      </Card>

      <Card title="Activity">
        {notifications.loading && !notifications.data ? <Loading /> : null}
        {notifications.data && notifications.data.length === 0 ? <Empty>No notifications yet.</Empty> : null}
        {notifications.data?.map((n) => (
          <div key={n.id} className="panel-stack" style={{ opacity: n.read_at ? 0.6 : 1 }}>
            <div className="panel-row">
              <strong>{n.title}</strong>
              <span className="panel-muted">{formatDate(n.created_at)}</span>
              {n.read_at ? null : (
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void read(n.id)}>O&apos;qilgan qilish</button>
              )}
            </div>
            {n.body ? <span className="panel-muted">{n.body}</span> : null}
            {n.resource_type === 'organization_invitation' ? (
              <Link className="panel-link" href="/organizations">Taklifni ko&apos;rish</Link>
            ) : null}
            {n.resource_type === 'tool_operation' && n.resource_id ? (
              <Link className="panel-link" href={`/operations#op-${n.resource_id}`}>Bu amalni ko&apos;rib chiqish</Link>
            ) : null}
          </div>
        ))}
      </Card>
    </PanelPage>
  );
}
