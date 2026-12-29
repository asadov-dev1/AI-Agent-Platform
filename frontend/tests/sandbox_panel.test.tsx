import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: vi.fn(),
}));
vi.mock('@/components/providers/workspace-project-provider', () => ({
  useWorkspaceProject: vi.fn(),
}));
vi.mock('@/lib/api/sandbox', () => ({
  createSandbox: vi.fn(),
  listSandboxes: vi.fn(),
  getSandboxEvents: vi.fn(),
  terminateSandbox: vi.fn(),
}));

import { SandboxPanel } from '@/components/chat/sandbox-panel';
import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import * as api from '@/lib/api/sandbox';
import type { SandboxItem, SandboxEventItem } from '@/types/api';

const requestAuthenticated = vi.fn();

const sandbox: SandboxItem = {
  id: 12,
  project_id: 5,
  user_id: 1,
  conversation_id: 7,
  status: 'completed',
  runtime: 'python',
  command: 'python3 main.py',
  files: { 'main.py': 'print(1)' },
  environment: {},
  stdout: 'salom\n',
  stderr: '',
  exit_code: 0,
  started_at: '2026-12-01T10:00:00Z',
  completed_at: '2026-12-01T10:00:02Z',
  created_at: '2026-12-01T10:00:00Z',
  updated_at: '2026-12-01T10:00:02Z',
  cpu_limit: null,
  memory_limit_mb: null,
  timeout_seconds: 30,
  max_output_bytes: 1024 * 1024,
};

const event: SandboxEventItem = {
  sandbox_id: 12,
  sequence: 1,
  event_type: 'sandbox_completed',
  payload: {},
  created_at: '2026-12-01T10:00:02Z',
};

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
    selectedProjectId: 5,
    setSelectedProjectId: vi.fn(),
    selectedWorkspaceId: 1,
    setSelectedWorkspaceId: vi.fn(),
    projects: [],
    workspaces: [],
    loading: false,
    error: null,
    refresh: vi.fn(),
  } as never);
  vi.mocked(api.listSandboxes).mockResolvedValue([]);
  vi.mocked(api.getSandboxEvents).mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('SandboxPanel', () => {
  it('shows an empty state and creates a sandbox with validated JSON inputs', async () => {
    vi.mocked(api.createSandbox).mockResolvedValue({ ...sandbox, id: 21, status: 'queued', stdout: null, exit_code: null });

    render(<SandboxPanel isOpen={true} conversationId={7} onClose={vi.fn()} />);
    expect(await screen.findByText(/Hali sandbox ishga tushirilmagan/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Buyruq'), { target: { value: "python3 -c \"print('salom')\"" } });
    fireEvent.change(screen.getByLabelText(/Fayllar/), { target: { value: '{"main.py": "print(1)"}' } });
    fireEvent.change(screen.getByLabelText(/Muhit/), { target: { value: '{"MODE": "test"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ishga tushirish' }));

    await waitFor(() => expect(api.createSandbox).toHaveBeenCalledWith(
      requestAuthenticated,
      {
        runtime: 'python',
        command: "python3 -c \"print('salom')\"",
        files: { 'main.py': 'print(1)' },
        environment: { MODE: 'test' },
        conversationId: 7,
        timeoutSeconds: 30,
        maxOutputBytes: 1024 * 1024,
      },
      5,
    ));
    expect(await screen.findByText(/Sandbox #21 navbatga qo.yildi/)).toBeTruthy();
  });

  it('rejects invalid file/environment JSON before calling the API', async () => {
    render(<SandboxPanel isOpen={true} conversationId={7} onClose={vi.fn()} />);
    await screen.findByText(/Hali sandbox ishga tushirilmagan/);

    fireEvent.change(screen.getByLabelText('Buyruq'), { target: { value: 'echo hi' } });
    fireEvent.change(screen.getByLabelText(/Fayllar/), { target: { value: '{"../secret": "x"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ishga tushirish' }));

    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(api.createSandbox).not.toHaveBeenCalled();
  });

  it('shows output, events and terminates an active sandbox', async () => {
    const running: SandboxItem = { ...sandbox, id: 12, status: 'running', stdout: null, stderr: null, exit_code: null };
    vi.mocked(api.listSandboxes).mockResolvedValue([running]);
    vi.mocked(api.getSandboxEvents).mockResolvedValue([event]);
    vi.mocked(api.terminateSandbox).mockResolvedValue({ ...running, status: 'terminated' });
    vi.spyOn(window, 'confirm').mockReturnValue(true);

    render(<SandboxPanel isOpen={true} conversationId={7} onClose={vi.fn()} />);
    expect(await screen.findByText('Sandbox #12')).toBeTruthy();
    const eventsList = await screen.findByRole('list', { name: 'Sandbox #12 hodisalari' });
    expect(eventsList.textContent).toContain('sandbox_completed');

    fireEvent.click(screen.getByRole('button', { name: "To'xtatish" }));
    await waitFor(() => expect(api.terminateSandbox).toHaveBeenCalledWith(requestAuthenticated, 12));
  });

  it('renders completed output and close control', async () => {
    const close = vi.fn();
    vi.mocked(api.listSandboxes).mockResolvedValue([sandbox]);
    vi.mocked(api.getSandboxEvents).mockResolvedValue([event]);

    render(<SandboxPanel isOpen={true} conversationId={7} onClose={close} />);
    expect(await screen.findByText('salom')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Sandbox panelini yopish' }));
    expect(close).toHaveBeenCalled();
  });
});
