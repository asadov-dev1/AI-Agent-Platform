import type { MessageItem } from '@/types/api';
import { parseReplyDelta, type ReplyDelta } from '@/lib/sse/reply-stream';

export interface ExecutionEventItem {
  execution_id: number;
  event_type: string;
  sequence: number;
  payload: Record<string, unknown>;
  created_at: string;
}

interface MessageStreamOptions {
  conversationId: number;
  getAccessToken: () => string | null;
  refreshSession: () => Promise<void>;
  onMessage: (message: MessageItem) => void;
  onExecutionEvent?: (event: ExecutionEventItem) => void;
  // Streamed reply text (`reply_delta` events), kept out of the timeline.
  onReplyDelta?: (delta: ReplyDelta) => void;
  onError?: (error: Error) => void;
  onOpen?: () => void;
  onClose?: () => void;
  // For durable replay: execution ID and last known sequence
  executionId?: number;
  lastSequence?: number;
}

interface StreamState {
  generation: number;
  authRetryCount: number;
  stopRequested: boolean;
  activeController: AbortController | null;
  reconnectTimer: number | null;
  reconnectGeneration: number;
  reconnectDelayMs: number;
  lastSequence: number;
  replayExecutionId?: number;
  replayLastSequence: number;
  // Resume position: the `id` of the last SSE event received. The server
  // encodes every followed execution's sequence in it, so sending it back
  // on reconnect yields exactly the events not yet seen.
  cursor: string | null;
}

// Durable execution progress events (rows of the execution event log).
const EXECUTION_EVENT_TYPES = new Set([
  'execution_queued',
  'agent_selected',
  'execution_started',
  'execution_contribution',
  'agent_started',
  'tool_started',
  'tool_completed',
  'tool_failed',
  'execution_completed',
  'execution_failed',
]);

type Unsubscribe = (() => void) & {
  updateReplayParams?: (executionId?: number, lastSequence?: number) => void;
};

export function subscribeToMessageStream({
  conversationId,
  getAccessToken,
  refreshSession,
  onMessage,
  onExecutionEvent,
  onReplyDelta,
  onError,
  onOpen,
  onClose,
  executionId,
  lastSequence = 0,
}: MessageStreamOptions): Unsubscribe {
  const state: StreamState = {
    generation: 0,
    authRetryCount: 0,
    stopRequested: false,
    activeController: null,
    reconnectTimer: null,
    reconnectGeneration: 0,
    reconnectDelayMs: 1000,
    lastSequence,
    replayExecutionId: executionId,
    replayLastSequence: lastSequence,
    cursor: null,
  };

  const baseUrl = (process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8001').replace(/\/$/, '');

  const buildStreamUrl = (): URL => {
    const url = new URL(`/api/v1/conversations/${conversationId}/messages/stream`, baseUrl);
    if (state.replayExecutionId !== undefined) {
      url.searchParams.set('execution_id', String(state.replayExecutionId));
      url.searchParams.set('sequence', String(state.replayLastSequence));
    }
    if (state.cursor !== null) {
      url.searchParams.set('cursor', state.cursor);
    }
    return url;
  };

  const updateReplayParams = (newExecutionId?: number, newLastSequence?: number): void => {
    if (newExecutionId !== undefined) {
      state.replayExecutionId = newExecutionId;
    }
    if (newLastSequence !== undefined) {
      state.replayLastSequence = newLastSequence;
    }
  };

  const clearReconnectTimer = () => {
    if (state.reconnectTimer !== null) {
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
  };

  const clearActiveController = () => {
    state.activeController?.abort();
    state.activeController = null;
  };

  const shutdown = () => {
    state.stopRequested = true;
    clearReconnectTimer();
    clearActiveController();
  };

  const connect = async (): Promise<void> => {
    if (state.stopRequested) {
      return;
    }

    const myGeneration = ++state.generation;
    state.authRetryCount = 0;

    clearActiveController();
    const controller = new AbortController();
    state.activeController = controller;

    try {
      const token = getAccessToken();
      if (!token) {
        onError?.(new Error('No access token available'));
        return;
      }

      const response = await fetch(buildStreamUrl().toString(), {
        method: 'GET',
        headers: {
          Authorization: `Bearer ${token}`,
        },
        signal: controller.signal,
        cache: 'no-store',
      });

      if (state.generation !== myGeneration) {
        controller.abort();
        return;
      }

      if (response.status === 401) {
        if (state.authRetryCount >= 1) {
          onError?.(new Error('Authentication failed after refresh'));
          shutdown();
          return;
        }

        state.authRetryCount = 1;

        try {
          await refreshSession();
        } catch {
          shutdown();
          onError?.(new Error('Authentication failed'));
          return;
        }

        if (state.generation !== myGeneration) {
          return;
        }

        return connect();
      }

      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.detail ?? `Stream unavailable (${response.status})`);
      }

      state.authRetryCount = 0;
      state.reconnectDelayMs = 1000;

      if (state.generation !== myGeneration) {
        return;
      }

      onOpen?.();

      if (!response.body) {
        if (state.stopRequested) return;
        scheduleReconnect();
        return;
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (!state.stopRequested) {
        if (state.generation !== myGeneration) {
          return;
        }

        const { done, value } = await reader.read();

        if (done) {
          // The server ends every stream after a bounded lifetime. Resume
          // from the cursor instead of silently going quiet.
          if (!state.stopRequested && state.generation === myGeneration) {
            scheduleReconnect();
          }
          break;
        }

        buffer += decoder.decode(value, { stream: true });

        const { events, remainder } = parseSseFrames(buffer);
        buffer = remainder;

        for (const event of events) {
          if (state.generation !== myGeneration) {
            return;
          }
          if (event.id) {
            state.cursor = event.id;
          }
          if (event.event === 'message_update') {
            const payload = parseMessagePayload(event.data);
            if (payload) {
              onMessage(payload);
            }
          } else if (event.event === 'reply_delta') {
            const delta = parseReplyDelta(event.data);
            if (delta && onReplyDelta) {
              onReplyDelta(delta);
            }
          } else if (onExecutionEvent && EXECUTION_EVENT_TYPES.has(event.event)) {
            try {
              const payload = JSON.parse(event.data);
              onExecutionEvent({
                execution_id: payload.execution_id ?? 0,
                event_type: event.event,
                sequence: payload.sequence ?? 0,
                payload,
                created_at: payload.created_at ?? new Date().toISOString(),
              });
              if (typeof payload.sequence === 'number' && payload.sequence > state.lastSequence) {
                state.lastSequence = payload.sequence;
              }
            } catch {
              // Ignore malformed execution events
            }
          }
        }
      }
    } catch (error) {
      if (state.stopRequested) {
        return;
      }

      if (error instanceof DOMException && error.name === 'AbortError') {
        return;
      }

      if (state.generation !== myGeneration) return;

      const err = error instanceof Error ? error : new Error('SSE stream interrupted');
      onError?.(err);

      scheduleReconnect();
    } finally {
      if (!state.stopRequested) {
        onClose?.();
      }
    }
  };

  const scheduleReconnect = () => {
    if (state.stopRequested) return;

    const myReconnectGen = ++state.reconnectGeneration;
    if (state.reconnectTimer !== null) {
      clearTimeout(state.reconnectTimer);
    }

    state.reconnectTimer = window.setTimeout(() => {
      if (state.reconnectGeneration !== myReconnectGen) return;
      if (state.stopRequested) return;
      connect();
    }, state.reconnectDelayMs);

    state.reconnectDelayMs = Math.min(state.reconnectDelayMs * 2, 15000);
  };

  connect();

  const unsubscribe = () => {
    shutdown();
  };
  unsubscribe.updateReplayParams = updateReplayParams;
  return unsubscribe;
}

interface SseEvent {
  event: string;
  data: string;
  id?: string;
}

function parseSseFrames(rawBuffer: string): { events: SseEvent[]; remainder: string } {
  const events: SseEvent[] = [];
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
    let eventId: string | undefined;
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
      } else if (line.startsWith('id:')) {
        eventId = line.slice('id:'.length).trim();
      }
    }

    if (dataLines.length > 0) {
      events.push({
        event: eventName,
        data: dataLines.join('\n'),
        ...(eventId ? { id: eventId } : {}),
      });
    }
  }

  return {
    events,
    remainder: remainder.slice(cursor),
  };
}

function parseMessagePayload(payload: string): MessageItem | null {
  try {
    const parsed = JSON.parse(payload) as Record<string, unknown>;

    if (typeof parsed.id !== 'number') {
      return null;
    }

    return {
      id: parsed.id,
      conversation_id: typeof parsed.conversation_id === 'number' ? parsed.conversation_id : 0,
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