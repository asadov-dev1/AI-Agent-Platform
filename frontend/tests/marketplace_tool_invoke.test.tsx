import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: vi.fn(),
}));
vi.mock('@/components/providers/workspace-project-provider', () => ({
  useWorkspaceProject: vi.fn(),
}));
vi.mock('@/lib/api/marketplace', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/marketplace')>();
  return {
    ...actual,
    searchListings: vi.fn(),
    listCategories: vi.fn(),
    listInstalls: vi.fn(),
    getListing: vi.fn(),
    invokeInstall: vi.fn(),
  };
});
vi.mock('@/lib/api/sandbox', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/sandbox')>();
  return {
    ...actual,
    getSandbox: vi.fn(),
    terminateSandbox: vi.fn(),
  };
});
vi.mock('@/lib/api/workspaces', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/workspaces')>();
  return { ...actual, listProjects: vi.fn() };
});

import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { DeveloperMarketplace } from '@/components/platform/developer-marketplace';
import * as marketplace from '@/lib/api/marketplace';
import * as sandboxApi from '@/lib/api/sandbox';
import * as workspaceApi from '@/lib/api/workspaces';
import type { Install } from '@/lib/api/marketplace';
import type { SandboxItem } from '@/types/api';

const requestAuthenticated = vi.fn();

const toolInstall: Install = {
  id: 21,
  listing_id: 9,
  listing_slug: 'echo-tool',
  listing_name: 'Echo Tool',
  kind: 'tool',
  status: 'enabled',
  installed_version: '1.0.0',
  published_version: '1.0.0',
  update_available: false,
  available_versions: ['1.0.0'],
  config_schema: [],
  granted_capabilities: ['sandbox:execute'],
  config: {},
  custom_agent_ref: null,
  workflow_id: null,
  health_status: null,
  health_checked_at: null,
  health_detail: null,
  created_at: '2026-12-01T00:00:00Z',
};

function sandbox(overrides: Partial<SandboxItem>): SandboxItem {
  return {
    id: 31,
    project_id: 7,
    user_id: 1,
    conversation_id: null,
    status: 'queued',
    runtime: 'python',
    command: 'python tool.py',
    files: {},
    environment: {},
    stdout: null,
    stderr: null,
    exit_code: null,
    started_at: null,
    completed_at: null,
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:00:00Z',
    cpu_limit: null,
    memory_limit_mb: null,
    timeout_seconds: 30,
    max_output_bytes: 256 * 1024,
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useAuth).mockReturnValue({
    isAuthenticated: true,
    status: 'authenticated',
    requestAuthenticated,
    getAccessToken: () => 'token',
    refreshSession: vi.fn().mockResolvedValue(undefined),
  } as never);
  vi.mocked(useWorkspaceProject).mockReturnValue({
    selectedProjectId: 7,
    setSelectedProjectId: vi.fn(),
    selectedWorkspaceId: 1,
    setSelectedWorkspaceId: vi.fn(),
    projects: [],
    workspaces: [],
    loading: false,
    error: null,
    refresh: vi.fn(),
  } as never);
  vi.mocked(marketplace.searchListings).mockResolvedValue([]);
  vi.mocked(marketplace.listCategories).mockResolvedValue([]);
  vi.mocked(marketplace.listInstalls).mockResolvedValue([toolInstall]);
  vi.mocked(marketplace.getListing).mockResolvedValue({
    id: 9,
    slug: 'echo-tool',
    kind: 'tool',
    name: 'Echo Tool',
    version: '1.0.0',
    content: {
      input_schema: {
        type: 'object',
        required: ['text'],
        properties: { text: { type: 'string' }, repeat: { type: 'integer' } },
      },
    },
  } as never);
  vi.mocked(workspaceApi.listProjects).mockResolvedValue([
    {
      id: 7, workspace_id: 1, name: 'Launch', description: null, owner_id: 1,
      created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
    } as never,
  ]);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('ToolInvokeControls', () => {
  it('validates JSON input and shows the sandbox result after invocation', async () => {
    vi.mocked(marketplace.invokeInstall).mockResolvedValue({ sandbox_id: 31, status: 'queued' });
    vi.mocked(sandboxApi.getSandbox).mockResolvedValue(sandbox({
      status: 'completed', exit_code: 0, stdout: '{"echo":"salom"}\n',
    }));

    render(<DeveloperMarketplace />);
    expect(await screen.findByText((_, el) => el?.tagName === 'P'
      && (el.textContent ?? '').includes('Kirish maydonlari: text* (string), repeat (integer)'))).toBeTruthy();
    expect(await screen.findByRole('option', { name: 'Launch' })).toBeTruthy();

    const input = screen.getByLabelText('Kirish (JSON)');
    fireEvent.change(input, { target: { value: '{' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ishga tushirish' }));
    expect((await screen.findByRole('alert')).textContent).toContain("Kirish noto'g'ri JSON.");
    expect(marketplace.invokeInstall).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: '{"repeat": 2}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ishga tushirish' }));
    expect((await screen.findByRole('alert')).textContent).toContain("Majburiy maydon yo'q: text");
    expect(marketplace.invokeInstall).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: '{"text":"salom","repeat":2}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ishga tushirish' }));

    await waitFor(() => expect(marketplace.invokeInstall).toHaveBeenCalledWith(
      requestAuthenticated, 21, 7, { text: 'salom', repeat: 2 },
    ));
    expect(await screen.findByText('Sandbox #31')).toBeTruthy();
    expect(await screen.findByText('{"echo":"salom"}')).toBeTruthy();
    expect(sandboxApi.getSandbox).toHaveBeenCalledWith(requestAuthenticated, 31);
  });

  it('shows an active run and terminates it', async () => {
    vi.mocked(marketplace.invokeInstall).mockResolvedValue({ sandbox_id: 31, status: 'queued' });
    vi.mocked(sandboxApi.getSandbox).mockResolvedValue(sandbox({ status: 'running' }));
    vi.mocked(sandboxApi.terminateSandbox).mockResolvedValue(sandbox({ status: 'terminated' }));
    vi.spyOn(window, 'confirm').mockReturnValue(true);

    render(<DeveloperMarketplace />);
    fireEvent.change(await screen.findByLabelText('Kirish (JSON)'), { target: { value: '{"text":"salom"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ishga tushirish' }));

    expect(await screen.findByText('Tool bajarilmoqda; natija avtomatik yangilanadi.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: "To'xtatish" }));
    await waitFor(() => expect(sandboxApi.terminateSandbox).toHaveBeenCalledWith(requestAuthenticated, 31));
    expect(await screen.findByText('Sandbox #31 to\'xtatildi.')).toBeTruthy();
  });

  it('shows a failure message and stderr for a failed run', async () => {
    vi.mocked(marketplace.invokeInstall).mockResolvedValue({ sandbox_id: 31, status: 'queued' });
    vi.mocked(sandboxApi.getSandbox).mockResolvedValue(sandbox({
      status: 'failed', exit_code: 1, stderr: 'Traceback: boom',
    }));

    render(<DeveloperMarketplace />);
    fireEvent.change(await screen.findByLabelText('Kirish (JSON)'), { target: { value: '{"text":"salom"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ishga tushirish' }));

    expect(await screen.findByText('Tool muvaffaqiyatsiz yakunlandi.')).toBeTruthy();
    expect(await screen.findByText('Traceback: boom')).toBeTruthy();
  });
});
