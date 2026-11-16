'use client';

import React from 'react';
import type { MessageItem } from '@/types/api';

interface MessageItemComponentProps {
  message: MessageItem;
  getModelDisplayName: (id: string) => string;
  getAgentDisplayName: (id: string) => string;
  onRetry?: (assistantId: number) => void;
  onSpeak?: (text: string) => void;
}

export function MessageItemComponent({ message, getModelDisplayName, getAgentDisplayName, onRetry, onSpeak }: MessageItemComponentProps) {
  const isUser = message.role === 'user';
  const isPending = message.status === 'pending';
  const isFailed = message.status === 'failed';
  return (
    <div key={message.id} className={`message-line ${isUser ? 'message-line-user' : ''}`}>
      <div className={`message-bubble ${isUser ? 'message-bubble-user' : ''} ${isFailed ? 'message-bubble-failed' : ''} ${isPending ? 'message-bubble-pending' : ''}`}>
        <div className="message-meta">
          <span>{isUser ? 'You' : 'Assistant'}</span>
          <span>{message.status}</span>
          {!isUser && message.selected_model && <span className="model-badge">Model: {getModelDisplayName(message.selected_model)}</span>}
          {!isUser && message.selected_agent_id && <span className="agent-badge">Agent: {getAgentDisplayName(message.selected_agent_id)}</span>}
        </div>
        <p className="message-text">{message.content}</p>
        {onSpeak && message.content && (
          <button type="button" onClick={() => onSpeak(message.content)} className="button-secondary retry-button" aria-label="Read this reply aloud">
            Listen
          </button>
        )}
        {isPending && <div className="message-state message-state-pending"><span className="message-state-dot" aria-hidden="true" />Processing…</div>}
        {isFailed && <div className="message-inline-error">{message.error ?? 'The assistant could not complete this request.'}</div>}
        {!isUser && isFailed && onRetry && (
          <button
            type="button"
            onClick={() => onRetry(message.id)}
            className="button-secondary retry-button"
            aria-label="Retry"
          >
            Retry
          </button>
        )}
      </div>
    </div>
  );
}