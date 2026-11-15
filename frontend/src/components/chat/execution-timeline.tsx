'use client';

import React from 'react';
import type { ExecutionEventItem } from '@/types/api';

interface ExecutionTimelineProps {
  events: ExecutionEventItem[];
  getModelDisplayName: (id: string) => string;
  getAgentDisplayName: (id: string) => string;
}

// The steps the timeline knows how to draw. The durable event log also
// holds entries that are not progress steps (`message_update` carries the
// message itself, which the chat already shows); those, and any type added
// later, must not appear as blank rows.
const TIMELINE_EVENT_TYPES = new Set([
  'execution_queued',
  'agent_selected',
  'execution_started',
  'execution_contribution',
  'tool_started',
  'tool_completed',
  'tool_failed',
  'execution_completed',
  'execution_failed',
]);

export function ExecutionTimeline({ events, getModelDisplayName, getAgentDisplayName }: ExecutionTimelineProps) {
  function renderStep(
    evt: ExecutionEventItem,
    getModelDisplayName: (id: string) => string,
    getAgentDisplayName: (id: string) => string
  ) {
    const isCompleted = evt.event_type === 'execution_completed';
    const isFailed = evt.event_type === 'execution_failed';
    const isRunning = evt.event_type === 'execution_started';
    const isQueued = evt.event_type === 'execution_queued';
    const isContribution = evt.event_type === 'execution_contribution';
    const isAgentSelected = evt.event_type === 'agent_selected';
    const isToolStarted = evt.event_type === 'tool_started';
    const isToolCompleted = evt.event_type === 'tool_completed';
    const isToolFailed = evt.event_type === 'tool_failed';
    return (
      <div key={`${evt.execution_id}:${evt.sequence}`} className={`execution-step ${isCompleted ? 'step-completed' : ''} ${isFailed ? 'step-failed' : ''} ${isRunning ? 'step-running' : ''} ${isQueued ? 'step-queued' : ''} ${isContribution ? 'step-contributing' : ''} ${isToolCompleted ? 'step-tool-completed' : ''} ${isToolFailed ? 'step-tool-failed' : ''}`}>
        <div className="execution-step-icon" aria-hidden="true">{isCompleted ? '✓' : isFailed ? '✕' : isRunning ? '◐' : isQueued ? '○' : isContribution ? '●' : isAgentSelected ? '◆' : isToolStarted ? '▷' : isToolCompleted ? '✅' : isToolFailed ? '❌' : ''}</div>
        <div className="execution-step-content">
          <div className="execution-step-label">{isQueued && 'Queued'}{isRunning && 'Running'}{isCompleted && 'Completed'}{isFailed && 'Failed'}{isContribution && 'Contributing'}{isAgentSelected && 'Agent Selected'}{isToolStarted && 'Tool Started'}{isToolCompleted && 'Tool Completed'}{isToolFailed && 'Tool Failed'}</div>
          <div className="execution-step-meta">
            {(evt.payload.agent_id as string | undefined) && <span className="agent-badge">Agent: {evt.payload.agent_id as string}</span>}
            {(evt.payload.tool_id as string | undefined) && <span className="tool-badge">Tool: {evt.payload.tool_id as string}</span>}
            {(evt.payload.model as string | undefined) && <span className="model-badge">Model: {evt.payload.model as string}</span>}
            {evt.created_at && <time className="execution-step-time">{new Date(evt.created_at).toLocaleTimeString()}</time>}
          </div>
          {isFailed && (evt.payload.error_message as string | undefined) && <div className="execution-step-error">{String(evt.payload.error_message)}</div>}
          {isContribution && (evt.payload.contribution as string | undefined) && (
            <div className="execution-step-contribution">{String(evt.payload.contribution)}</div>
          )}
          {isToolCompleted && (evt.payload.result as string | undefined) && (
            <div className="execution-step-result">{String(evt.payload.result)}</div>
          )}
        </div>
      </div>
    );
  }

  const steps = events.filter(e => TIMELINE_EVENT_TYPES.has(e.event_type));
  if (steps.length === 0) return null;

  return (
    <div className="execution-timeline" aria-label="Execution timeline">
      <div className="execution-timeline-header"><span className="execution-timeline-title">Execution</span><span className="execution-timeline-id">#{steps[0].execution_id}</span></div>
      <div className="execution-timeline-steps">{steps.map(e => renderStep(e, getModelDisplayName, getAgentDisplayName))}</div>
    </div>
  );
}