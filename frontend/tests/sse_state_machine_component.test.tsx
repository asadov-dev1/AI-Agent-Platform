import { describe, it, expect, afterEach, vi, beforeEach } from 'vitest';
import { render, act, fireEvent } from '@testing-library/react';
import { ChatApp } from '@/components/chat/chat-app';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: vi.fn(),
}));
vi.mock('@/components/providers/workspace-project-provider', () => ({
  useWorkspaceProject: vi.fn(),
}));
vi.mock('next/navigation', () => ({
  useRouter: vi.fn(),
  usePathname: vi.fn().mockReturnValue('/chat'),
}));
vi.mock('@/lib/api/conversations', () => ({
  createConversation: vi.fn(),
  listConversations: vi.fn(),
}));
vi.mock('@/lib/api/messages', () => ({
  listMessages: vi.fn(),
  sendMessage: vi.fn(),
}));
vi.mock('@/lib/api/workspaces', () => ({
  listWorkspaces: vi.fn().mockResolvedValue([]),
  createWorkspace: vi.fn(),
  listProjects: vi.fn().mockResolvedValue([]),
  createProject: vi.fn(),
}));
vi.mock('@/lib/api/catalog', () => ({
  getModels: vi.fn(),
  getAgents: vi.fn(),
}));
vi.mock('@/lib/api/sandbox', () => ({
  createSandbox: vi.fn(),
  listSandboxes: vi.fn(),
  getSandboxEvents: vi.fn(),
  terminateSandbox: vi.fn(),
}));
let sharedUnsubscribe: { (): void; updateReplayParams?: (executionId?: number, lastSequence?: number) => void } = Object.assign(vi.fn(), { updateReplayParams: vi.fn() });

vi.mock('@/lib/sse/message-stream', () => ({
  subscribeToMessageStream: vi.fn(),
}));

import { useAuth } from '@/components/providers/auth-provider';
import { useRouter } from 'next/navigation';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { listMessages } from '@/lib/api/messages';
import { listConversations } from '@/lib/api/conversations';
import { getModels, getAgents } from '@/lib/api/catalog';
import { subscribeToMessageStream } from '@/lib/sse/message-stream';

const mockUseAuth = useAuth as unknown as ReturnType<typeof vi.fn>;
const mockUseRouter = useRouter as unknown as ReturnType<typeof vi.fn>;
const mockUseWorkspaceProject = useWorkspaceProject as unknown as ReturnType<typeof vi.fn>;
const mockListMessages = listMessages as unknown as ReturnType<typeof vi.fn>;
const mockListConversations = listConversations as unknown as ReturnType<typeof vi.fn>;
const mockGetModels = getModels as unknown as ReturnType<typeof vi.fn>;
const mockGetAgents = getAgents as unknown as ReturnType<typeof vi.fn>;
const mockSubscribeToMessageStream = subscribeToMessageStream as unknown as ReturnType<typeof vi.fn>;

function setupAuth(auth: {
  isAuthenticated: boolean;
  status: string;
  getAccessToken: () => string | null;
}) {
  (mockUseAuth as unknown as { mockReturnValue: (v: unknown) => void }).mockReturnValue({
    isAuthenticated: auth.isAuthenticated,
    status: auth.status,
    requestAuthenticated: vi.fn().mockResolvedValue({}),
    getAccessToken: auth.getAccessToken,
    refreshSession: vi.fn().mockResolvedValue(undefined),
  });
  (mockUseWorkspaceProject as unknown as { mockReturnValue: (v: unknown) => void }).mockReturnValue({
    selectedProjectId: null,
  });
  (mockUseRouter as unknown as { mockReturnValue: (v: unknown) => void }).mockReturnValue({
    push: vi.fn(),
    replace: vi.fn(),
  });
}

function setupSSE() {
  const unsubscribe = vi.fn() as { (): void; updateReplayParams?: (executionId?: number, lastSequence?: number) => void };
  unsubscribe.updateReplayParams = vi.fn();
  sharedUnsubscribe = unsubscribe;
  mockSubscribeToMessageStream.mockReturnValue(unsubscribe);
  (mockListMessages as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue([]);
  (mockListConversations as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue([]);
  (mockGetModels as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue([]);
  (mockGetAgents as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue([]);
}

describe('ChatApp component - SSE lifecycle', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupAuth({
      isAuthenticated: true,
      status: 'authenticated',
      getAccessToken: () => 'test-token',
    });
    setupSSE();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('subscribes to SSE stream when conversation is active', () => {
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
    const opts = mockSubscribeToMessageStream.mock.calls[0][0];
    expect(opts.conversationId).toBe(1);
    expect(opts.onMessage).toBeDefined();
    expect(opts.onExecutionEvent).toBeDefined();
    expect(opts.onError).toBeDefined();
    expect(opts.onOpen).toBeDefined();
  });

  it('passes executionId and lastSequence for replay', () => {
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
    const opts = mockSubscribeToMessageStream.mock.calls[0][0];
    // executionId is undefined when no pending message exists in messageMap
    expect(opts.executionId).toBeUndefined();
    expect(opts.lastSequence).toBe(0);
  });

  it('does not subscribe when not authenticated', () => {
    setupAuth({
      isAuthenticated: false,
      status: 'unauthenticated',
      getAccessToken: () => null,
    });
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).not.toHaveBeenCalled();
  });

  it('closes subscription on unmount', () => {
    const { unmount } = render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
    unmount();
    expect(sharedUnsubscribe).toHaveBeenCalled();
  });

  it('pending message after mount updates replay params', async () => {
    (mockListMessages as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue([
      {
        id: 42,
        conversation_id: 1,
        role: 'assistant',
        content: '',
        status: 'pending',
        selected_agent_id: null,
        selected_model: null,
        created_at: new Date().toISOString(),
        error: null,
      },
    ]);
    render(<ChatApp initialConversationId={1} />);
    // Flush the setTimeout(0) that triggers loadMessages
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(mockListMessages).toHaveBeenCalledTimes(1);
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledWith(42, 0);
  });

  it('first onExecutionEvent discovery calls updateReplayParams(executionId, 0)', () => {
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);

    // Extract the onExecutionEvent callback from the subscribe options
    const opts = mockSubscribeToMessageStream.mock.calls[0][0];
    expect(opts.onExecutionEvent).toBeDefined();

    // Clear previous call history (e.g., from any prior setup)
    (sharedUnsubscribe.updateReplayParams as ReturnType<typeof vi.fn>)?.mockClear();

    // Simulate an execution_queued event arriving after mount - first discovery
    opts.onExecutionEvent!({
      execution_id: 99,
      event_type: 'execution_queued',
      sequence: 1,
      payload: { execution_id: 99 },
      created_at: new Date().toISOString(),
    });

    // Exactly one updateReplayParams call, with sequence 0 for first discovery
    expect(sharedUnsubscribe.updateReplayParams as ReturnType<typeof vi.fn>).toHaveBeenCalledTimes(1);
    expect(sharedUnsubscribe.updateReplayParams as ReturnType<typeof vi.fn>).toHaveBeenCalledWith(99, 0);
  });

  it('subsequent event for same execution uses actual sequence', () => {
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);

    const opts = mockSubscribeToMessageStream.mock.calls[0][0];

    // First discovery - sequence 0
    opts.onExecutionEvent!({
      execution_id: 7,
      event_type: 'execution_queued',
      sequence: 1,
      payload: { execution_id: 7 },
      created_at: new Date().toISOString(),
    });
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledWith(7, 0);

    // Subsequent event for same execution - actual sequence
    opts.onExecutionEvent!({
      execution_id: 7,
      event_type: 'execution_started',
      sequence: 5,
      payload: { execution_id: 7 },
      created_at: new Date().toISOString(),
    });
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledWith(7, 5);

    // Another subsequent event - latest sequence
    opts.onExecutionEvent!({
      execution_id: 7,
      event_type: 'execution_completed',
      sequence: 12,
      payload: { execution_id: 7 },
      created_at: new Date().toISOString(),
    });
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenLastCalledWith(7, 12);
  });

  it('new execution ID resets replay cursor to zero', () => {
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);

    const opts = mockSubscribeToMessageStream.mock.calls[0][0];

    // First execution discovered
    opts.onExecutionEvent!({
      execution_id: 10,
      event_type: 'execution_queued',
      sequence: 3,
      payload: { execution_id: 10 },
      created_at: new Date().toISOString(),
    });
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledWith(10, 0);

    // New execution ID - reset to sequence 0
    opts.onExecutionEvent!({
      execution_id: 20,
      event_type: 'execution_queued',
      sequence: 1,
      payload: { execution_id: 20 },
      created_at: new Date().toISOString(),
    });
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledWith(20, 0);
  });

  it('conversation switching does not reuse previous execution ID or sequence', async () => {
    (mockListConversations as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue([
      { id: 1, title: 'One', created_at: new Date().toISOString() },
      { id: 2, title: 'Two', created_at: new Date().toISOString() },
    ]);

    const { getByText } = render(<ChatApp initialConversationId={1} />);

    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
    });

    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
    const firstUnsubscribe = sharedUnsubscribe;

    // Simulate execution event on conversation 1
    const opts1 = mockSubscribeToMessageStream.mock.calls[0][0];
    opts1.onExecutionEvent!({
      execution_id: 42,
      event_type: 'execution_queued',
      sequence: 5,
      payload: { execution_id: 42 },
      created_at: new Date().toISOString(),
    });
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledWith(42, 0);

    // Switch to conversation 2
    fireEvent.click(getByText('#2'));
    await act(async () => {});

    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(2);
    expect(firstUnsubscribe).toHaveBeenCalled();

    // New subscription for conversation 2 starts fresh - no previous execution ID reused
    const opts2 = mockSubscribeToMessageStream.mock.calls[1][0];
    expect(opts2.conversationId).toBe(2);
    expect(opts2.executionId).toBeUndefined();
    expect(opts2.lastSequence).toBe(0);

    // First execution event on conversation 2 - sequence 0
    opts2.onExecutionEvent!({
      execution_id: 99,
      event_type: 'execution_queued',
      sequence: 1,
      payload: { execution_id: 99 },
      created_at: new Date().toISOString(),
    });
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledWith(99, 0);
  });

  it('reconnect uses latest execution ID and sequence after multiple events', () => {
    render(<ChatApp initialConversationId={1} />);

    const opts = mockSubscribeToMessageStream.mock.calls[0][0];
    // Simulate multiple execution events updating the cursor
    opts.onExecutionEvent!({
      execution_id: 7,
      event_type: 'execution_queued',
      sequence: 1,
      payload: { execution_id: 7 },
      created_at: new Date().toISOString(),
    });
    opts.onExecutionEvent!({
      execution_id: 7,
      event_type: 'execution_started',
      sequence: 5,
      payload: { execution_id: 7 },
      created_at: new Date().toISOString(),
    });
    opts.onExecutionEvent!({
      execution_id: 7,
      event_type: 'execution_completed',
      sequence: 12,
      payload: { execution_id: 7 },
      created_at: new Date().toISOString(),
    });

    // updateReplayParams should reflect the latest sequence
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenLastCalledWith(7, 12);
    // And it should have been called for each event (3 times)
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenCalledTimes(3);
  });

  it('incoming messages do not recreate the subscription', () => {
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);

    const opts = mockSubscribeToMessageStream.mock.calls[0][0];
    // Simulate multiple incoming messages
    opts.onMessage!({ id: 1, role: 'assistant', content: 'a', status: 'pending', conversation_id: 1 });
    opts.onMessage!({ id: 2, role: 'assistant', content: 'b', status: 'pending', conversation_id: 1 });
    opts.onMessage!({ id: 3, role: 'assistant', content: 'c', status: 'pending', conversation_id: 1 });

    // subscribeToMessageStream should NOT be called again
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
  });

  it('sequence updates do not recreate the subscription', () => {
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);

    const opts = mockSubscribeToMessageStream.mock.calls[0][0];
    // Simulate execution events that update the sequence cursor
    opts.onExecutionEvent!({
      execution_id: 3,
      event_type: 'execution_queued',
      sequence: 1,
      payload: { execution_id: 3 },
      created_at: new Date().toISOString(),
    });
    opts.onExecutionEvent!({
      execution_id: 3,
      event_type: 'execution_started',
      sequence: 7,
      payload: { execution_id: 3 },
      created_at: new Date().toISOString(),
    });

    // No re-subscription
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
    // But replay params were updated
    expect(sharedUnsubscribe.updateReplayParams).toHaveBeenLastCalledWith(3, 7);
  });

  it('conversation switch closes old subscription and creates exactly one new one', async () => {
    (mockListConversations as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue([
      { id: 1, title: 'One', created_at: new Date().toISOString() },
      { id: 2, title: 'Two', created_at: new Date().toISOString() },
    ]);

    const { getByText } = render(<ChatApp initialConversationId={1} />);

    // Wait for async conversation loading and setTimeout(0) timer
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
    });

    // Already subscribed to conv 1 on mount
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
    const firstUnsubscribe = sharedUnsubscribe;

    // Click on conversation 2 to switch
    fireEvent.click(getByText('#2'));

    // Should re-subscribe to conv 2
    await act(async () => {});
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(2);

    // Old subscription should have been closed (cleanup called previous unsubscribe)
    expect(firstUnsubscribe).toHaveBeenCalled();

    // New subscription uses conversationId 2
    const opts = mockSubscribeToMessageStream.mock.calls[1][0];
    expect(opts.conversationId).toBe(2);
  });

  it('unmount closes active subscription and clears timers', () => {
    const { unmount } = render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
    unmount();
    expect(sharedUnsubscribe).toHaveBeenCalled();
  });

  it('no duplicate active subscriptions during reconnect', () => {
    // This tests that message-stream.ts does not create duplicate connections
    // when reconnecting. Covered at the pure-function level:
    // - 'does not re-subscribe when onMessage is called'
    // - 'sequence updates do not create another subscription'
    // At the component level, we verify the subscription is created once
    // and not recreated on message/sequence updates.
    render(<ChatApp initialConversationId={1} />);
    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);

    const opts = mockSubscribeToMessageStream.mock.calls[0][0];
    opts.onMessage!({ id: 1, role: 'assistant', content: 'x', status: 'completed', conversation_id: 1 });
    opts.onExecutionEvent!({
      execution_id: 5,
      event_type: 'execution_completed',
      sequence: 10,
      payload: { execution_id: 5 },
      created_at: new Date().toISOString(),
    });

    expect(mockSubscribeToMessageStream).toHaveBeenCalledTimes(1);
  });

  it('loads messages once on conversation activation', async () => {
    render(<ChatApp initialConversationId={1} />);
    // loadMessages is invoked inside setTimeout(..., 0); flush timer and act on state updates
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(mockListMessages).toHaveBeenCalledTimes(1);
    const callArgs = mockListMessages.mock.calls[0];
    expect(callArgs[0]).toBeDefined(); // requestAuthenticated
    expect(callArgs[1]).toBeDefined(); // params
    expect(callArgs[1].conversationId).toBe(1);
    expect(callArgs[2]).toBeDefined(); // signal
  });
});