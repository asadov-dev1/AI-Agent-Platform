import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const auth = vi.hoisted(() => ({ requestAuthenticated: vi.fn() }));

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    status: 'authenticated',
    requestAuthenticated: auth.requestAuthenticated,
  }),
}));
vi.mock('@/components/providers/workspace-project-provider', () => ({
  useWorkspaceProject: () => ({
    selectedProjectId: null,
    projects: [],
    workspaces: [],
    loading: false,
    error: null,
    refresh: vi.fn(),
  }),
}));
vi.mock('@/lib/api/marketplace', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/marketplace')>();
  return {
    ...actual,
    searchListings: vi.fn(),
    listCategories: vi.fn(),
    listInstalls: vi.fn(),
    getConnection: vi.fn(),
    setOAuth2Credentials: vi.fn(),
    setApiKey: vi.fn(),
    deleteCredentials: vi.fn(),
    checkHealth: vi.fn(),
    oauthStart: vi.fn(),
    listReviews: vi.fn(),
  };
});
vi.mock('@/lib/api/sandbox', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/sandbox')>();
  return { ...actual, getSandbox: vi.fn(), terminateSandbox: vi.fn() };
});
vi.mock('@/lib/api/workspaces', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/workspaces')>();
  return { ...actual, listProjects: vi.fn() };
});

import { DeveloperMarketplace } from '@/components/platform/developer-marketplace';
import { ListingDetailView } from '@/components/platform/marketplace-detail';
import * as marketplace from '@/lib/api/marketplace';
import type { Connection, Install, ListingDetail } from '@/lib/api/marketplace';

const integration = (overrides: Partial<Install> = {}): Install => ({
  id: 33,
  listing_id: 77,
  listing_slug: 'oauth-integration',
  listing_name: 'OAuth Integration',
  kind: 'integration',
  status: 'enabled',
  installed_version: '1.0.0',
  published_version: '1.0.0',
  update_available: false,
  available_versions: ['1.0.0'],
  config_schema: [],
  granted_capabilities: ['integration:connect'],
  config: {},
  custom_agent_ref: null,
  workflow_id: null,
  health_status: null,
  health_checked_at: null,
  health_detail: null,
  created_at: '2026-12-01T00:00:00Z',
  ...overrides,
});

const connection = (authType: string, overrides: Partial<Connection> = {}): Connection => ({
  install_id: 33,
  auth_type: authType,
  connected: false,
  hint: null,
  expires_at: null,
  health_status: null,
  health_checked_at: null,
  health_detail: null,
  ...overrides,
});

const listing: ListingDetail = {
  id: 77,
  slug: 'oauth-integration',
  kind: 'integration',
  name: 'OAuth Integration',
  summary: 'Connects to a provider',
  description: '',
  category: 'productivity',
  tags: [],
  pricing_model: 'free',
  price_cents: 0,
  currency: 'USD',
  billing_interval: null,
  trial_days: 0,
  publisher: { slug: 'acme', display_name: 'Acme', verified: true },
  version: '1.0.0',
  capabilities: ['integration:connect'],
  risk_level: 'low',
  compatible: true,
  install_count: 1,
  rating_average: null,
  rating_count: 0,
  installed: true,
  visibility: 'public',
  entitled: true,
  content: {},
  changelog: '',
  versions: ['1.0.0'],
  run_count_30d: 0,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
};

const assign = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  window.sessionStorage.clear();
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...window.location, origin: 'http://localhost:3100', assign },
  });
  vi.mocked(marketplace.searchListings).mockResolvedValue([]);
  vi.mocked(marketplace.listCategories).mockResolvedValue([]);
  vi.mocked(marketplace.listReviews).mockResolvedValue([]);
  vi.mocked(marketplace.listInstalls).mockResolvedValue([integration()]);
  vi.mocked(marketplace.getConnection).mockResolvedValue(connection('oauth2'));
  vi.mocked(marketplace.setOAuth2Credentials).mockResolvedValue(connection('oauth2'));
  vi.mocked(marketplace.setApiKey).mockResolvedValue(connection('api_key', { connected: true, hint: 'sk-…' }));
  vi.mocked(marketplace.oauthStart).mockResolvedValue({ authorize_url: 'https://provider.example/authorize?state=abc' });
});

afterEach(() => {
  cleanup();
});

describe('marketplace integration controls', () => {
  it('saves OAuth2 client credentials and starts the OAuth connect flow', async () => {
    render(<DeveloperMarketplace />);

    const idInput = await screen.findByLabelText('OAuth client ID');
    const secretInput = screen.getByLabelText('OAuth client secret');
    const save = screen.getByRole('button', { name: 'Save client credentials' });
    expect(save).toHaveProperty('disabled', true);

    fireEvent.change(idInput, { target: { value: 'client-id' } });
    fireEvent.change(secretInput, { target: { value: 'client-secret' } });
    expect(save).toHaveProperty('disabled', false);
    expect(screen.getByRole('button', { name: 'Connect with OAuth' })).toHaveProperty('disabled', true);
    expect(screen.getByText('Save the client credentials before connecting.')).toBeTruthy();

    fireEvent.click(save);
    await waitFor(() => expect(marketplace.setOAuth2Credentials).toHaveBeenCalledWith(
      auth.requestAuthenticated, 33, 'client-id', 'client-secret',
    ));

    const connect = screen.getByRole('button', { name: 'Connect with OAuth' });
    await waitFor(() => expect(connect).toHaveProperty('disabled', false));
    fireEvent.click(connect);
    await waitFor(() => expect(marketplace.oauthStart).toHaveBeenCalledWith(
      auth.requestAuthenticated, 33, 'http://localhost:3100/integrations/callback',
    ));
    expect(window.sessionStorage.getItem('pending_oauth_install_id')).toBe('33');
    expect(assign).toHaveBeenCalledWith('https://provider.example/authorize?state=abc');
  });

  it('renders no-credential and API-key integrations and links to the integrations page', async () => {
    vi.mocked(marketplace.listInstalls).mockResolvedValue([
      integration({ id: 33, listing_name: 'Public Feed' }),
      integration({ id: 34, listing_name: 'Keyed Feed' }),
    ]);
    vi.mocked(marketplace.getConnection).mockImplementation(async (_r, id) => (
      id === 33 ? connection('none', { install_id: 33, connected: true }) : connection('api_key', { install_id: 34 })
    ));

    render(<DeveloperMarketplace />);
    expect(await screen.findByText('No credentials needed for this integration.')).toBeTruthy();
    const keyInput = screen.getByLabelText('API key');
    fireEvent.change(keyInput, { target: { value: 'sk-12345678' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save key' }));
    await waitFor(() => expect(marketplace.setApiKey).toHaveBeenCalledWith(
      auth.requestAuthenticated, 34, 'sk-12345678',
    ));
    const links = screen.getAllByRole('link', { name: 'Manage all integrations' });
    expect(links).toHaveLength(2);
    expect(links.every((link) => link.getAttribute('href') === '/integrations')).toBe(true);
  });

  it('directs installed integration listings to the integrations page', async () => {
    render(<ListingDetailView listing={listing} onBack={vi.fn()} onPublisher={vi.fn()} onChange={vi.fn()} />);
    const link = await screen.findByRole('link', { name: 'Set up credentials in Integrations' });
    expect(link.getAttribute('href')).toBe('/integrations');
  });
});
