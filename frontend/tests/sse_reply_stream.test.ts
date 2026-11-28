import { describe, it, expect, afterEach, vi } from 'vitest';
import { subscribeToMessageStream } from '@/lib/sse/message-stream';
import { applyReplyDelta, mergeStreamingReplies, parseReplyDelta } from '@/lib/sse/reply-stream';

const d = (segment: string, offset: number, text: string) => ({ execution_id: 7, segment, offset, text });

describe('reply_delta assembly', () => {
  it('appends contiguous fragments', () => {
    let s = applyReplyDelta(undefined, d('a', 0, 'Hel'));
    s = applyReplyDelta(s, d('a', 3, 'lo'));
    expect(s).toEqual({ segment: 'a', text: 'Hello' });
  });

  it('trims duplicates replayed after a reconnect', () => {
    let s = applyReplyDelta(undefined, d('a', 0, 'Hello'));
    s = applyReplyDelta(s, d('a', 0, 'Hel'));
    s = applyReplyDelta(s, d('a', 3, 'lo world'));
    expect(s?.text).toBe('Hello world');
  });

  it('a new segment replaces the previous one (tool round, fallback, retry)', () => {
    let s = applyReplyDelta(undefined, d('a', 0, 'Let me check'));
    s = applyReplyDelta(s, d('b', 0, 'Answer'));
    expect(s).toEqual({ segment: 'b', text: 'Answer' });
  });

  it('never papers over a gap', () => {
    const s = applyReplyDelta(applyReplyDelta(undefined, d('a', 0, 'ab')), d('a', 5, 'xyz'));
    expect(s?.text).toBe('ab');
    expect(applyReplyDelta(undefined, d('a', 4, 'late'))).toBeUndefined();
  });

  it('keeps the same object when nothing changes', () => {
    const replies = mergeStreamingReplies({}, d('a', 0, 'x'));
    expect(mergeStreamingReplies(replies, d('a', 0, 'x'))).toBe(replies);
  });

  it('rejects malformed payloads', () => {
    expect(parseReplyDelta('{"execution_id":1,"segment":"a","offset":-1,"text":"x"}')).toBeNull();
    expect(parseReplyDelta('nope')).toBeNull();
  });
});

describe('subscribeToMessageStream reply_delta routing', () => {
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

  it('routes reply_delta to onReplyDelta, not the execution timeline, and advances the cursor', async () => {
    vi.useFakeTimers();
    const frames =
      'id: 7:3\nevent: reply_delta\ndata: {"execution_id":7,"sequence":3,"segment":"a","offset":0,"text":"Hi"}\n\n' +
      'id: 7:4\nevent: reply_delta\ndata: {"execution_id":7,"sequence":4,"segment":"a","offset":2,"text":" there"}\n\n';
    const urls: string[] = [];
    globalThis.fetch = vi.fn(async (input: Parameters<typeof fetch>[0]) => {
      urls.push(String(input));
      return new Response(urls.length === 1 ? frames : '', { status: 200 });
    }) as unknown as typeof fetch;
    const onReplyDelta = vi.fn();
    const onExecutionEvent = vi.fn();
    const stop = subscribeToMessageStream({
      conversationId: 1, getAccessToken: () => 't', refreshSession: vi.fn(),
      onMessage: vi.fn(), onExecutionEvent, onReplyDelta,
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(onReplyDelta.mock.calls.map(([x]) => x.text)).toEqual(['Hi', ' there']);
    expect(onExecutionEvent).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);
    expect(new URL(urls[1]).searchParams.get('cursor')).toBe('7:4');
    stop();
  });
});
