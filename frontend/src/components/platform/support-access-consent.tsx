'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, ErrorNote, Loading, formatDate } from '@/components/ui/panel';
import { decideSupportGrant, mySupportGrants } from '@/lib/api/support-access';
import { useLoader } from '@/lib/use-loader';

/** The account owner's consent for support access. A platform administrator
 * sees nothing private until it is approved here; access is read-only
 * conversations, ends automatically, can be revoked at any time and every
 * view is recorded in the audit log. */
export function SupportAccessConsent(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const grants = useLoader((req) => mySupportGrants(req), [], 30000);
  const [error, setError] = useState<string | null>(null);
  const act = async (id: number, d: 'approve' | 'deny' | 'revoke') => {
    setError(null);
    try { await decideSupportGrant(r, id, d); await grants.reload(); } catch (e) { setError(e instanceof Error ? e.message : 'Request failed'); }
  };
  return (
    <Card title="Support access">
      <p className="panel-muted">Platform support can view your conversations only with your approval, for a limited time, read-only. Your password, API keys and connected-service credentials are never visible to support.</p>
      <ErrorNote message={error || grants.error} />
      {!grants.data ? <Loading /> : grants.data.length === 0 ? <p className="panel-muted">No support access has been requested for your account.</p> : (
        <ul className="support-grants">
          {grants.data.map((g) => (
            <li key={g.id} className="support-grant">
              <div className="panel-row"><Badge value={g.status} /> <strong>{g.requested_by_username ?? 'An administrator'}</strong> <span className="panel-muted">requested {formatDate(g.created_at)} · {g.duration_minutes} minutes</span></div>
              <p>“{g.reason}”</p>
              {g.status === 'approved' && g.expires_at ? <p className="panel-muted">Access ends {formatDate(g.expires_at)}.</p> : null}
              <div className="panel-row">
                {g.status === 'pending' ? <>
                  <button type="button" className="button-primary" onClick={() => void act(g.id, 'approve')}>Approve for {g.duration_minutes} minutes</button>
                  <button type="button" className="button-secondary" onClick={() => void act(g.id, 'deny')}>Deny</button>
                </> : null}
                {g.status === 'approved' ? <button type="button" className="button-secondary" onClick={() => void act(g.id, 'revoke')}>End access now</button> : null}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
