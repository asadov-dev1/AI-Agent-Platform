import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { subscribeToMessageStream } from '@/lib/sse/message-stream';

function sseResponse(frames: string): Response {
  return new Response(new TextEncoder().encode(frames), {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  });
}

describe('subscribeToMessageStream - durable progress and resume cursor', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('forwards every progress event type and resumes from the last event id after the server ends the stream', async () => {
    const capturedUrls: string[] = [];
    const firstStream =
      'id: 0:0\nevent: stream_ready\ndata: {"cursor":"0:0"}\n\n' +
      'id: 7:2\nevent: agent_selected\ndata: {"execution_id":7,"sequence":2,"event_type":"agent_selected","agent_id":"coder_agent","created_at":"2026-11-15T00:00:00+00:00"}\n\n' +
      'id: 7:4\nevent: tool_started\ndata: {"execution_id":7,"sequence":4,"event_type":"tool_started","tool_id":"calculator","created_at":"2026-11-15T00:00:01+00:00"}\n\n' +
      'id: 7:5\nevent: tool_completed\ndata: {"execution_id":7,"sequence":5,"event_type":"tool_completed","tool_id":"calculator","created_at":"2026-11-15T00:00:02+00:00"}\n\n' +
      'event: message_update\ndata: {"id":7,"role":"assistant","content":"","status":"pending"}\n\n' +
      'event: stream_end\ndata: {"reason":"timeout_or_disconnect"}\n\n';

    const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0]) => {
      capturedUrls.push(String(input));
      return capturedUrls.length === 1 ? sseResponse(firstStream) : sseResponse('');
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const onExecutionEvent = vi.fn();
    const onMessage = vi.fn();
    const unsubscribe = subscribeToMessageStream({
      conversationId: 3,
      getAccessToken: () => 'token',
      refreshSession: vi.fn().mockResolvedValue(undefined),
      onMessage,
      onExecutionEvent,
    });

    await vi.advanceTimersByTimeAsync(0);

    expect(capturedUrls[0]).not.toContain('cursor=');
    expect(onExecutionEvent.mock.calls.map(([evt]) => [evt.execution_id, evt.sequence, evt.event_type])).toEqual([
      [7, 2, 'agent_selected'],
      [7, 4, 'tool_started'],
      [7, 5, 'tool_completed'],
    ]);
    expect(onExecutionEvent.mock.calls[0][0].created_at).toBe('2026-11-15T00:00:00+00:00');
    expect(onMessage).toHaveBeenCalledTimes(1);

    // The server closed the stream: the client reconnects by itself and
    // sends the id of the last durable event it received.
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(new URL(capturedUrls[1]).searchParams.get('cursor')).toBe('7:5');

    unsubscribe();
  });

  it('does not reconnect after unsubscribe even if the stream then ends', async () => {
    const fetchMock = vi.fn(async () => sseResponse('id: 0:0\nevent: stream_ready\ndata: {"cursor":"0:0"}\n\n'));
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const unsubscribe = subscribeToMessageStream({
      conversationId: 3,
      getAccessToken: () => 'token',
      refreshSession: vi.fn().mockResolvedValue(undefined),
      onMessage: vi.fn(),
    });
    unsubscribe();

    await vi.advanceTimersByTimeAsync(60000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
