// Assembles a streaming assistant reply from durable `reply_delta` events.
//
// Each event carries {execution_id, segment, offset, text}. A segment is one
// streaming completion: every LLM round (a tool round, a fallback model, a
// retried attempt) starts a new one, and only the newest is shown. `offset`
// is where `text` starts within its segment, so a duplicate (replayed after
// a reconnect) is trimmed and a gap is never papered over. The final
// `message_update` is authoritative and replaces whatever was streamed.

export interface ReplyDelta {
  execution_id: number;
  segment: string;
  offset: number;
  text: string;
}

export interface StreamingReply {
  segment: string;
  text: string;
}

export function parseReplyDelta(data: string): ReplyDelta | null {
  try {
    const parsed = JSON.parse(data) as Record<string, unknown>;
    if (
      typeof parsed.execution_id !== 'number' ||
      typeof parsed.segment !== 'string' ||
      typeof parsed.offset !== 'number' ||
      typeof parsed.text !== 'string' ||
      parsed.offset < 0
    ) {
      return null;
    }
    return {
      execution_id: parsed.execution_id,
      segment: parsed.segment,
      offset: parsed.offset,
      text: parsed.text,
    };
  } catch {
    return null;
  }
}

export function applyReplyDelta(current: StreamingReply | undefined, delta: ReplyDelta): StreamingReply | undefined {
  const base: StreamingReply =
    current && current.segment === delta.segment ? current : { segment: delta.segment, text: '' };
  const end = delta.offset + delta.text.length;
  if (delta.offset > base.text.length) {
    // A gap: an earlier fragment of this segment was not seen. Keep what is
    // known; the durable log replays it on reconnect and the final
    // message_update carries the whole reply regardless.
    return current && current.segment === delta.segment ? current : undefined;
  }
  if (end <= base.text.length) {
    return base === current ? current : base; // duplicate of text already shown
  }
  return { segment: base.segment, text: base.text + delta.text.slice(base.text.length - delta.offset) };
}

export function mergeStreamingReplies(
  replies: Record<number, StreamingReply>,
  delta: ReplyDelta,
): Record<number, StreamingReply> {
  const next = applyReplyDelta(replies[delta.execution_id], delta);
  if (next === replies[delta.execution_id]) return replies;
  const updated = { ...replies };
  if (next) updated[delta.execution_id] = next;
  else delete updated[delta.execution_id];
  return updated;
}
