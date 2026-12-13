import type { AuthenticatedRequest as Req } from '@/lib/api/client';
import type { SaGrant } from '@/lib/api/super-admin';

export type SupportGrant = SaGrant;
const B = '/api/v1/account/support-access';
export const mySupportGrants = (r: Req) => r<SupportGrant[]>(B);
export const decideSupportGrant = (r: Req, id: number, decision: 'approve' | 'deny' | 'revoke') =>
  r<SupportGrant>(`${B}/${id}/${decision}`, { method: 'POST' });
