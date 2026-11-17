'use client';

import React from 'react';

import { CopyButton, MessageContent } from '@/components/chat/message-content';
import type { MessageItem } from '@/types/api';

interface MessageItemComponentProps {
  message: MessageItem;
  getModelDisplayName: (id: string) => string;
  getAgentDisplayName: (id: string) => string;
  onRetry?: (assistantId: number) => void;
  onSpeak?: (text: string) => void;
}

function timeOf(value: string): { short: string; full: string } | null {
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  return { short: d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }), full: d.toLocaleString() };
}

export function MessageItemComponent({ message, getModelDisplayName, getAgentDisplayName, onRetry, onSpeak }: MessageItemComponentProps) {
  const isUser = message.role === 'user';
  const isPending = message.status === 'pending';
  const isFailed = message.status === 'failed';
  const time = timeOf(message.created_at);
  return (
    <article
      className={`message-line ${isUser ? 'message-line-user' : ''}`}
      aria-label={isUser ? 'Your message' : 'Assistant reply'}
      aria-busy={isPending || undefined}
    >
      <div className={`message-bubble ${isUser ? 'message-bubble-user' : ''} ${isFailed ? 'message-bubble-failed' : ''} ${isPending ? 'message-bubble-pending' : ''}`}>
        <div className="message-meta">
          <span className="message-author">{isUser ? 'You' : 'Assistant'}</span>
          {time ? <time dateTime={message.created_at} title={time.full} suppressHydrationWarning>{time.short}</time> : null}
          {!isUser && message.selected_agent_id && <span className="agent-badge">{getAgentDisplayName(message.selected_agent_id)}</span>}
          {!isUser && message.selected_model && <span className="model-badge">{getModelDisplayName(message.selected_model)}</span>}
        </div>
        {message.content ? (
          isUser ? <p className="message-text">{message.content}</p> : <MessageContent text={message.content} />
        ) : null}
        {isPending && <div className="message-state message-state-pending" role="status"><span className="message-state-dot" aria-hidden="true" />Working on it…</div>}
        {isFailed && <div className="message-inline-error" role="alert">{message.error ?? 'The assistant could not complete this request.'}</div>}
        {!isPending && (message.content || (isFailed && onRetry)) ? (
          <div className="message-actions">
            {message.content ? <CopyButton text={message.content} label={isUser ? 'Copy message' : 'Copy reply'} /> : null}
            {onSpeak && message.content ? (
              <button type="button" onClick={() => onSpeak(message.content)} className="message-action" aria-label="Read this reply aloud">Listen</button>
            ) : null}
            {!isUser && isFailed && onRetry ? (
              <button type="button" onClick={() => onRetry(message.id)} className="message-action message-action-strong" aria-label="Retry">Retry</button>
            ) : null}
          </div>
        ) : null}
      </div>
    </article>
  );
}
