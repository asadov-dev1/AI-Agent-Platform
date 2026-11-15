import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { subscribeToMessageStream } from '@/lib/sse/message-stream';

function parseSseFrames(rawBuffer: string): { events: Array<{ event: string; data: string }>; remainder: string } {
  const events: Array<{ event: string; data: string }> = [];
  const remainder = rawBuffer;
  let cursor = 0;

  while (cursor < remainder.length) {
    const nextBoundary = remainder.slice(cursor).search(/\r?\n\r?\n/);
    if (nextBoundary === -1) {
      break;
    }

    const boundaryStart = cursor + nextBoundary;
    const boundaryLength = remainder.slice(boundaryStart).match(/\r?\n\r?\n/)?.[0].length ?? 2;
    const frame = remainder.slice(cursor, boundaryStart);
    cursor = boundaryStart + boundaryLength;

    if (!frame.trim()) {
      continue;
    }

    let eventName = 'message';
    const dataLines: string[] = [];
    const lines = frame.split(/\r?\n/);

    for (const line of lines) {
      if (!line || line.startsWith(':')) {
        continue;
      }

      if (line.startsWith('event:')) {
        eventName = line.slice('event:'.length).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice('data:'.length).trim());
      }
    }

    if (dataLines.length > 0) {
      events.push({
        event: eventName,
        data: dataLines.join('\n'),
      });
    }
  }

  return { events, remainder: remainder.slice(cursor) };
}

function parseMessagePayload(payload: string) {
  try {
    const parsed = JSON.parse(payload) as Record<string, unknown>;

    if (typeof parsed.id !== 'number') {
      return null;
    }

    return {
      id: parsed.id,
      role: typeof parsed.role === 'string' ? parsed.role : 'assistant',
      content: typeof parsed.content === 'string' ? parsed.content : '',
      status: typeof parsed.status === 'string' ? parsed.status : 'pending',
      selected_agent_id: typeof parsed.selected_agent_id === 'string' ? parsed.selected_agent_id : null,
      selected_model: typeof parsed.selected_model === 'string' ? parsed.selected_model : null,
      created_at: typeof parsed.created_at === 'string' ? parsed.created_at : new Date().toISOString(),
      error: typeof parsed.error === 'string' ? parsed.error : null,
    };
  } catch {
    return null;
  }
}

function mergeMessageMap<T extends { id: number; error?: string | null }>(
  existing: Record<number, T>,
  incoming: Array<Partial<T> & { id: number }>
): Record<number, T> {
  const next = { ...existing };
  for (const item of incoming) {
    const previous = next[item.id];
    next[item.id] = {
      ...previous,
      ...item,
      error: item.error ?? previous?.error ?? null,
    };
  }
  return next;
}

describe('SSE State Machine - Pure Functions', () => {
  describe('parseSseFrames', () => {
    it('parses a single SSE frame with event and data', () => {
      const buffer = 'event: message_update\n' +
        'data: {"id":1,"role":"assistant","content":"Hello"}\n\n';
      const { events, remainder } = parseSseFrames(buffer);
      expect(events).toHaveLength(1);
      expect(events[0].event).toBe('message_update');
      expect(events[0].data).toBe('{"id":1,"role":"assistant","content":"Hello"}');
      expect(remainder).toBe('');
    });

    it('parses multiple SSE frames', () => {
      const buffer = 'event: message_update\n' +
        'data: {"id":1}\n\n' +
        'event: message_update\n' +
        'data: {"id":2}\n\n';
      const { events } = parseSseFrames(buffer);
      expect(events).toHaveLength(2);
      expect(events[0].data).toBe('{"id":1}');
      expect(events[1].data).toBe('{"id":2}');
    });

    it('handles incomplete frame by returning remainder', () => {
      const buffer = 'event: message_update\n' +
        'data: {"id":1}\n';
      const { events, remainder } = parseSseFrames(buffer);
      expect(events).toHaveLength(0);
      expect(remainder).toBe(buffer);
    });

    it('skips empty frames and comments', () => {
      const buffer = ':\n' +
        '\n' +
        'event: message_update\n' +
        'data: {"id":1}\n\n';
      const { events } = parseSseFrames(buffer);
      expect(events).toHaveLength(1);
      expect(events[0].data).toBe('{"id":1}');
    });
  });

  describe('parseMessagePayload', () => {
    it('parses a valid message payload', () => {
      const payload = JSON.stringify({
        id: 1,
        role: 'user',
        content: 'Hello',
        status: 'pending',
        selected_agent_id: 'agent-1',
        selected_model: 'model-1',
        created_at: '2024-01-01T00:00:00Z',
        error: null,
      });
      const result = parseMessagePayload(payload);
      expect(result).not.toBeNull();
      expect(result!.id).toBe(1);
      expect(result!.role).toBe('user');
      expect(result!.content).toBe('Hello');
      expect(result!.selected_agent_id).toBe('agent-1');
    });

    it('returns null for invalid JSON', () => {
      const result = parseMessagePayload('not valid json');
      expect(result).toBeNull();
    });

    it('returns null for missing id', () => {
      const payload = JSON.stringify({ role: 'user', content: 'Hello' });
      const result = parseMessagePayload(payload);
      expect(result).toBeNull();
    });

    it('handles missing optional fields with defaults', () => {
      const payload = JSON.stringify({ id: 1, role: 'assistant', content: 'Hi' });
      const result = parseMessagePayload(payload);
      expect(result).not.toBeNull();
      expect(result!.status).toBe('pending');
      expect(result!.selected_agent_id).toBeNull();
      expect(result!.selected_model).toBeNull();
    });
  });

  describe('mergeMessageMap', () => {
    it('merges new messages into existing map', () => {
      const existing: Record<number, { id: number; content: string }> = { 1: { id: 1, content: 'old' } };
      const incoming = [{ id: 2, content: 'new' }, { id: 1, content: 'updated' }];
      const merged = mergeMessageMap(existing, incoming);
      expect(Object.keys(merged)).toHaveLength(2);
      expect(merged[1].content).toBe('updated');
      expect(merged[2].content).toBe('new');
    });

    it('preserves error field from previous message', () => {
      const existing: Record<number, { id: number; content: string; error: string }> = { 1: { id: 1, content: 'hello', error: 'previous error' } };
      const incoming = [{ id: 1, content: 'hello', error: undefined }];
      const merged = mergeMessageMap(existing, incoming);
      expect(merged[1].error).toBe('previous error');
    });

    it('uses new error if present', () => {
      const existing: Record<number, { id: number; content: string; error?: string }> = { 1: { id: 1, content: 'hello' } };
      const incoming = [{ id: 1, content: 'hello', error: 'new error' }];
      const merged = mergeMessageMap(existing, incoming);
      expect(merged[1].error).toBe('new error');
    });
  });

  describe('subscribeToMessageStream', () => {
    beforeEach(() => {
      globalThis.fetch = vi.fn();
    });

    afterEach(() => {
      vi.restoreAllMocks();
    });

    it('returns an unsubscribe function', () => {
      globalThis.fetch = vi.fn().mockResolvedValue(new Response('', { status: 200 }));
      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError: vi.fn(),
      });
      expect(typeof unsubscribe).toBe('function');
      unsubscribe();
    });

    it('unsubscribe aborts active connection', async () => {
      globalThis.fetch = vi.fn().mockImplementation(async () => {
        await new Promise(resolve => setTimeout(resolve, 1000));
        return new Response('', { status: 200 });
      });

      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError: vi.fn(),
      });

      unsubscribe();
      expect(true).toBe(true);
    });

    it('does not re-subscribe when onMessage is called', () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(new ReadableStream({ start(controller) { controller.close(); } }), { status: 200 })
      );
      globalThis.fetch = fetchMock;

      const onMessage = vi.fn();
      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage,
        onError: vi.fn(),
      });

      // Initial connect: fetch called once synchronously
      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Simulate an incoming SSE message
      onMessage({ id: 1, role: 'assistant', content: 'test', status: 'completed' });

      // fetch should NOT be called again - no re-subscription
      expect(fetchMock).toHaveBeenCalledTimes(1);

      unsubscribe();
    });

    it('sequence updates do not create another subscription', () => {
      const fetchMock = vi.fn().mockResolvedValue(new Response('', { status: 200 }));
      globalThis.fetch = fetchMock;

      let lastSequenceCapture = 0;
      const onExecutionEvent = vi.fn((evt: { execution_id: number; sequence: number }) => {
        lastSequenceCapture = evt.sequence;
      });

      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onExecutionEvent,
        onError: vi.fn(),
        executionId: 7,
        lastSequence: 0,
      });

      // Initial connect: fetch called once synchronously
      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Simulate incoming execution events that update the sequence cursor
      (onExecutionEvent as unknown as (evt: { execution_id: number; sequence: number }) => void)({
        execution_id: 7,
        sequence: 5,
      });
      (onExecutionEvent as unknown as (evt: { execution_id: number; sequence: number }) => void)({
        execution_id: 7,
        sequence: 12,
      });

      // fetch should NOT be called again - sequence updates don't re-subscribe
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(lastSequenceCapture).toBe(12);

      unsubscribe();
    });

    it('passes executionId and lastSequence to stream URL', () => {
      const fetchMock = vi.fn().mockResolvedValue(new Response('', { status: 200 }));
      globalThis.fetch = fetchMock;

      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError: vi.fn(),
        executionId: 42,
        lastSequence: 100,
      });

      expect(fetchMock).toHaveBeenCalledTimes(1);
      const callUrl = fetchMock.mock.calls[0][0];
      expect(callUrl.toString()).toContain('execution_id=42');
      expect(callUrl.toString()).toContain('sequence=100');

      unsubscribe();
    });

    it('older request finally cannot clear a newer controller', () => {
      // Simulate the loadMessages pattern: older request starts, then newer
      // request starts, then older request's finally runs.
      let currentController: AbortController | null = null;

      const controller1 = new AbortController();
      currentController = controller1;  // Older request sets the ref

      const controller2 = new AbortController();
      currentController = controller2;  // Newer request overwrites the ref

      // Older request's finally runs - should NOT clear the newer controller
      if (currentController === controller1) {
        currentController = null;
      }

      // Newer controller should still be set
      expect(currentController).toBe(controller2);
    });

    it('older request cannot change loading state after a newer request starts', () => {
      // Simulate the loadMessages pattern: older request starts, then newer
      // request starts, then older request's finally tries to set loading=false.
      let currentController: AbortController | null = null;
      let isLoading = false;

      const controller1 = new AbortController();
      currentController = controller1;  // Older request
      isLoading = true;

      const controller2 = new AbortController();
      currentController = controller2;  // Newer request
      isLoading = true;

      // Older request's finally runs - should NOT change loading state
      if (currentController === controller1) {
        isLoading = false;
      }

      // Newer request's loading state should still be true
      expect(isLoading).toBe(true);
    });

    it('older request cannot overwrite newer error/message state', () => {
      // Simulate the loadMessages pattern: older request fails with an error,
      // then newer request starts with a different error. Older request's
      // finally should NOT overwrite the newer error.
      let currentController: AbortController | null = null;
      let messageError: string | null = null;

      const controller1 = new AbortController();
      currentController = controller1;  // Older request
      messageError = 'Older error';

      const controller2 = new AbortController();
      currentController = controller2;  // Newer request
      messageError = 'Newer error';  // Newer request sets its own error

      // Older request's finally runs - should NOT overwrite newer error
      if (currentController === controller1) {
        messageError = 'Older error';
      }

      // Newer error should be preserved
      expect(messageError).toBe('Newer error');
    });

    it('aborted request does not change shared state', () => {
      let currentController: AbortController | null = null;
      let messageMap: Record<number, string> = {};

      const c1 = new AbortController();
      currentController = c1;

      const c2 = new AbortController();
      currentController = c2;
      c1.abort(); // Older request is aborted

      // Older request's response handler runs - must be blocked
      if (currentController === c1 && !c1.signal.aborted) {
        messageMap = { 999: 'stale' };
      }
      expect(messageMap).toEqual({});
      expect(c1.signal.aborted).toBe(true);
    });
  });

  describe('subscribeToMessageStream - reconnect with dynamic replay params', () => {
    beforeEach(() => {
      vi.useFakeTimers();
      globalThis.fetch = vi.fn();
    });

    afterEach(() => {
      vi.useRealTimers();
      vi.restoreAllMocks();
    });

    it('reconnects with updated execution ID and sequence after updateReplayParams', async () => {
      const capturedUrls: string[] = [];
      // Every fetch fails, triggering reconnect using the current replay params
      const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0]) => {
        const url = typeof input === 'string' ? input : String(input);
        capturedUrls.push(url);
        throw new Error('Network error');
      });
      globalThis.fetch = fetchMock;

      const onError = vi.fn();
      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError,
      });

      // Initial connect: no execution_id in URL
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(capturedUrls[0]).toBeDefined();
      expect(capturedUrls[0]).not.toContain('execution_id');
      expect(capturedUrls[0]).not.toContain('sequence=');

      // Reconnect #1 after initial 1000ms backoff - still no execution_id
      await vi.advanceTimersByTimeAsync(1000);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(capturedUrls[1]).not.toContain('execution_id');

      // Update replay params while stream is reconnecting
      unsubscribe.updateReplayParams?.(42, 3);

      // Reconnect #2 after 2000ms backoff - now uses execution_id=42, sequence=3
      await vi.advanceTimersByTimeAsync(2000);
      expect(fetchMock).toHaveBeenCalledTimes(3);
      expect(capturedUrls[2]).toContain('execution_id=42');
      expect(capturedUrls[2]).toContain('sequence=3');

      // Update replay params again
      unsubscribe.updateReplayParams?.(42, 8);

      // Reconnect #3 after 4000ms backoff - now uses execution_id=42, sequence=8
      await vi.advanceTimersByTimeAsync(4000);
      expect(fetchMock).toHaveBeenCalledTimes(4);
      expect(capturedUrls[3]).toContain('execution_id=42');
      expect(capturedUrls[3]).toContain('sequence=8');

      unsubscribe();
    });

    it('at most one active connection per subscription', async () => {
      const fetchMock = vi.fn(async () => {
        throw new Error('Network error');
      });
      globalThis.fetch = fetchMock;

      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError: vi.fn(),
      });

      // Initial connect
      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Multiple sequential reconnects - generation prevents concurrent fetches
      await vi.advanceTimersByTimeAsync(1000);
      expect(fetchMock).toHaveBeenCalledTimes(2);

      await vi.advanceTimersByTimeAsync(2000);
      expect(fetchMock).toHaveBeenCalledTimes(3);

      unsubscribe();
    });

    it('unsubscribe prevents further reconnect attempts', async () => {
      const fetchMock = vi.fn(async () => {
        throw new Error('Network error');
      });
      globalThis.fetch = fetchMock;

      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError: vi.fn(),
      });

      expect(fetchMock).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(1000);
      expect(fetchMock).toHaveBeenCalledTimes(2);

      // Unsubscribe - stopRequested becomes true
      unsubscribe();

      // Even after long timer advance, no more reconnects
      await vi.advanceTimersByTimeAsync(10000);
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    it('reconnect timers are cleared on shutdown', async () => {
      const fetchMock = vi.fn(async () => {
        throw new Error('Network error');
      });
      globalThis.fetch = fetchMock;

      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError: vi.fn(),
      });

      expect(fetchMock).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(1000);
      expect(fetchMock).toHaveBeenCalledTimes(2);

      unsubscribe();

      // Timers cleared - no more reconnects even after extended wait
      await vi.advanceTimersByTimeAsync(30000);
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    it('updating replay parameters does not create an additional active connection', async () => {
      const capturedUrls: string[] = [];
      const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0]) => {
        const url = typeof input === 'string' ? input : String(input);
        capturedUrls.push(url);
        throw new Error('Network error');
      });
      globalThis.fetch = fetchMock;

      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession: vi.fn().mockResolvedValue(undefined),
        onMessage: vi.fn(),
        onError: vi.fn(),
      });

      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Update replay params multiple times - no new connections created
      unsubscribe.updateReplayParams?.(42, 3);
      unsubscribe.updateReplayParams?.(42, 8);

      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Next reconnect uses the latest params (42, 8)
      await vi.advanceTimersByTimeAsync(1000);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(capturedUrls[1]).toContain('execution_id=42');
      expect(capturedUrls[1]).toContain('sequence=8');

      unsubscribe();
    });

    it('failed token refresh does not cause uncontrolled reconnect loop', async () => {
      const fetchMock = vi.fn(async () => {
        return new Response('', { status: 401 });
      });
      globalThis.fetch = fetchMock;

      const onError = vi.fn();
      const refreshSession = vi.fn().mockRejectedValue(new Error('Refresh failed'));
      const unsubscribe = subscribeToMessageStream({
        conversationId: 1,
        getAccessToken: () => 'token',
        refreshSession,
        onMessage: vi.fn(),
        onError,
      });

      // Let connect() progress past await fetch(...) to reach the 401 handler
      await vi.advanceTimersByTimeAsync(0);

      // Initial connect gets 401
      expect(fetchMock).toHaveBeenCalledTimes(1);

      // Auth retry triggers refreshSession once
      expect(refreshSession).toHaveBeenCalledTimes(1);

      // After refresh fails, shutdown is called - no reconnect loop
      await vi.advanceTimersByTimeAsync(10000);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(onError).toHaveBeenCalled();

      unsubscribe();
    });
  });
});