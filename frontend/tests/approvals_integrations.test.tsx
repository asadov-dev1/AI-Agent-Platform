import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const auth = vi.hoisted(() => ({ requestAuthenticated: vi.fn() }));

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    status: 'authenticated',
    requestAuthenticated: auth.requestAuthenticated,
  }),
}));
vi.mock('@/lib/api/platform', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/platform')>();
  return { ...actual, listApprovals: vi.fn(), decideApproval: vi.fn() };
});
vi.mock('@/lib/api/marketplace', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/marketplace')>();
  return {
    ...actual,
    listInstalls: vi.fn(),
    getConnection: vi.fn(),
    setOAuth2Credentials: vi.fn(),
    setApiKey: vi.fn(),
    deleteCredentials: vi.fn(),
    checkHealth: vi.fn(),
    oauthStart: vi.fn(),
    setInstallEnabled: vi.fn(),
  };
});

import { ApprovalsPanel } from '@/components/platform/approvals-panel';
import { IntegrationsPanel } from '@/components/platform/integrations-panel';
import * as marketplace from '@/lib/api/marketplace';
import * as platform from '@/lib/api/platform';
import type { ApprovalItem } from '@/types/platform';
import type { Connection, Install } from '@/lib/api/marketplace';

const approval = (over: Partial<ApprovalItem> = {}): ApprovalItem => ({
  id: 5, execution_id: 9, workflow_run_id: null, tool_id: 'http_request', risk_level: 'high',
  arguments: { url: 'https://example.invalid' }, status: 'pending', reason: null,
  created_at: '2026-12-01T10:00:00Z', expires_at: '2026-12-01T11:00:00Z', decided_at: null, ...over,
});

const install = (over: Partial<Install> = {}): Install => ({
  id: 33, listing_id: 77, listing_slug: 'oauth-integration', listing_name: 'OAuth Integration',
  kind: 'integration', status: 'enabled', installed_version: '1.0.0', published_version: '1.0.0',
  update_available: false, available_versions: ['1.0.0'], config_schema: [],
  granted_capabilities: ['integration:connect'], config: {}, custom_agent_ref: null, workflow_id: null,
  health_status: null, health_checked_at: null, health_detail: null,
  created_at: '2026-12-01T00:00:00Z', ...over,
});

const connection = (over: Partial<Connection> = {}): Connection => ({
  install_id: 33, auth_type: 'oauth2', connected: false, hint: null, expires_at: null,
  health_status: null, health_checked_at: null, health_detail: null, ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(platform.listApprovals).mockResolvedValue([approval()]);
  vi.mocked(platform.decideApproval).mockResolvedValue(approval({ status: 'approved' }));
  vi.mocked(marketplace.listInstalls).mockResolvedValue([install()]);
  vi.mocked(marketplace.getConnection).mockResolvedValue(connection());
  vi.mocked(marketplace.setOAuth2Credentials).mockResolvedValue(connection());
  vi.mocked(marketplace.setApiKey).mockResolvedValue(connection({ auth_type: 'api_key', connected: true, hint: 'sk-…' }));
});

afterEach(() => { cleanup(); });

describe('ApprovalsPanel', () => {
  it('lists pending approvals, approves with the reason and filters through the API', async () => {
    render(<ApprovalsPanel />);
    expect(await screen.findByText(/http_request/)).toBeTruthy();
    expect(screen.getByText(/Xavf darajasi: high/)).toBeTruthy();
    expect(platform.listApprovals).toHaveBeenCalledWith(auth.requestAuthenticated, 'pending');

    fireEvent.change(screen.getByLabelText('Sabab'), { target: { value: 'looks safe' } });
    fireEvent.click(screen.getByRole('button', { name: 'Tasdiqlash' }));
    await waitFor(() => expect(platform.decideApproval).toHaveBeenCalledWith(
      auth.requestAuthenticated, 5, 'approve', 'looks safe',
    ));
    await waitFor(() => expect(platform.listApprovals).toHaveBeenCalledTimes(2));

    fireEvent.change(screen.getByLabelText('Holat'), { target: { value: 'all' } });
    await waitFor(() => expect(platform.listApprovals).toHaveBeenCalledWith(auth.requestAuthenticated, undefined));
  });
});

describe('IntegrationsPanel', () => {
  it('filters non-integration installs, saves OAuth credentials and reports an api-key save', async () => {
    vi.mocked(marketplace.listInstalls).mockResolvedValue([
      install(),
      install({ id: 34, listing_name: 'Keyed Feed' }),
      install({ id: 35, listing_name: 'Other Agent', kind: 'agent' }),
    ]);
    vi.mocked(marketplace.getConnection).mockImplementation(async (_r, id) => (
      id === 33 ? connection() : connection({ install_id: 34, auth_type: 'api_key' })
    ));
    render(<IntegrationsPanel />);

    const idInput = await screen.findByLabelText('Client ID');
    expect(screen.queryByText('Other Agent')).toBeNull();
    const oauthCard = idInput.closest('.panel-card') as HTMLElement;
    const saveOAuth = within(oauthCard).getByRole('button', { name: 'Saqlash' });
    expect(saveOAuth).toHaveProperty('disabled', true);
    fireEvent.change(idInput, { target: { value: 'client-id' } });
    fireEvent.change(within(oauthCard).getByLabelText('Client Secret'), { target: { value: 'client-secret' } });
    expect(saveOAuth).toHaveProperty('disabled', false);
    fireEvent.click(saveOAuth);
    await waitFor(() => expect(marketplace.setOAuth2Credentials).toHaveBeenCalledWith(
      auth.requestAuthenticated, 33, 'client-id', 'client-secret',
    ));
    expect(await within(oauthCard).findByText('OAuth mijoz ma\'lumotlari saqlandi')).toBeTruthy();

    const keyInput = screen.getByLabelText('API kaliti');
    const keyCard = keyInput.closest('.panel-card') as HTMLElement;
    fireEvent.change(keyInput, { target: { value: 'sk-12345678' } });
    fireEvent.click(within(keyCard).getByRole('button', { name: 'Saqlash' }));
    await waitFor(() => expect(marketplace.setApiKey).toHaveBeenCalledWith(
      auth.requestAuthenticated, 34, 'sk-12345678',
    ));
    expect(await screen.findByText('API kaliti saqlandi')).toBeTruthy();
  });
});
