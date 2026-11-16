import { buildApiUrl } from '@/lib/api/client';
import type { AuthenticatedRequest } from '@/lib/api/platform';
import type { BrowserAction, BrowserSession, BrowserStatus, BrowserStepInput } from '@/types/browser';

type Req = AuthenticatedRequest;
const base = '/api/v1/browser';

export const getBrowserStatus = (r: Req) => r<BrowserStatus>(`${base}/status`, { method: 'GET' });
export const listBrowserSessions = (r: Req) => r<BrowserSession[]>(`${base}/sessions?limit=50`, { method: 'GET' });
export const createBrowserSession = (r: Req, body: { project_id: number; name: string; allowed_domains: string[] }) =>
  r<BrowserSession>(`${base}/sessions`, { method: 'POST', json: body });
export const closeBrowserSession = (r: Req, id: number) => r<BrowserSession>(`${base}/sessions/${id}`, { method: 'DELETE' });
export const listBrowserActions = (r: Req, sessionId: number) =>
  r<BrowserAction[]>(`${base}/sessions/${sessionId}/actions?limit=20`, { method: 'GET' });
export const getBrowserAction = (r: Req, id: number) => r<BrowserAction>(`${base}/actions/${id}`, { method: 'GET' });
export const runBrowserSteps = (r: Req, sessionId: number, steps: BrowserStepInput[], confirmed: boolean) =>
  r<BrowserAction>(`${base}/sessions/${sessionId}/actions`, { method: 'POST', json: { steps, confirmed } });
export const cancelBrowserAction = (r: Req, id: number) => r<BrowserAction>(`${base}/actions/${id}/cancel`, { method: 'POST' });

/** Screenshots need the bearer token, so they are fetched and shown as object URLs. */
export async function fetchScreenshot(actionId: number, token: string | null): Promise<string | null> {
  const response = await fetch(buildApiUrl(`${base}/actions/${actionId}/screenshot`), {
    headers: { Authorization: `Bearer ${token ?? ''}` }, cache: 'no-store',
  });
  return response.ok ? URL.createObjectURL(await response.blob()) : null;
}
