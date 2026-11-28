'use client';

import React from 'react';
import type { ExecutionEventItem } from '@/types/api';

interface ExecutionTimelineProps {
  events: ExecutionEventItem[];
  getModelDisplayName: (id: string) => string;
  getAgentDisplayName: (id: string) => string;
  /** Approve/reject a pending human-in-the-loop request. */
  onDecideApproval?: (approvalId: number, decision: 'approve' | 'reject') => void;
  /** Cancel the running execution. */
  onCancel?: () => void;
}

const EXTRA_LABELS: Record<string, string> = {
  execution_cancelled: 'Cancelled',
  approval_requested: 'Approval needed',
  approval_resolved: 'Approval decided',
  memory_recalled: 'Memory recalled',
  model_fallback: 'Model fallback',
  agent_started: 'Agent working',
};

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
  'execution_cancelled',
  'approval_requested',
  'approval_resolved',
  'memory_recalled',
  'model_fallback',
  'agent_started',
]);

export function ExecutionTimeline({ events, getModelDisplayName, getAgentDisplayName, onDecideApproval, onCancel }: ExecutionTimelineProps) {
  const resolvedApprovals = new Set(
    events.filter(e => e.event_type === 'approval_resolved').map(e => e.payload.approval_id as number),
  );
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
          {EXTRA_LABELS[evt.event_type] && <div className="execution-step-label">{EXTRA_LABELS[evt.event_type]}</div>}
          {evt.event_type === 'approval_requested' && (
            <div className="execution-step-result">
              <div>{String(evt.payload.tool_id)} ({String(evt.payload.risk_level)} risk) — {JSON.stringify(evt.payload.arguments)}</div>
              {onDecideApproval && !resolvedApprovals.has(evt.payload.approval_id as number) && (
                <div className="approval-actions">
                  <button type="button" className="button-primary panel-button-sm" onClick={() => onDecideApproval(evt.payload.approval_id as number, 'approve')}>Approve</button>
                  <button type="button" className="button-secondary panel-button-sm" onClick={() => onDecideApproval(evt.payload.approval_id as number, 'reject')}>Reject</button>
                </div>
              )}
            </div>
          )}
          {evt.event_type === 'approval_resolved' && <div className="execution-step-result">{String(evt.payload.status)}</div>}
          {evt.event_type === 'memory_recalled' && <div className="execution-step-result">{String(evt.payload.count)} memories used</div>}
          {evt.event_type === 'model_fallback' && <div className="execution-step-result">{String(evt.payload.failed_model)} → {String(evt.payload.next_model)} ({String(evt.payload.reason)})</div>}
          {isFailed && (evt.payload.error_message as string | undefined) && <div className="execution-step-error">{String(evt.payload.error_message)}</div>}
          {evt.event_type === 'agent_started' && (
            <div className="execution-step-result">{String(evt.payload.agent_name ?? evt.payload.agent_id)} ({String(evt.payload.position)}/{String(evt.payload.total)})</div>
          )}
          {isContribution && (evt.payload.error as string | undefined) && (
            <div className="execution-step-error">{String(evt.payload.agent_name ?? evt.payload.agent_id)} failed: {String(evt.payload.error)}</div>
          )}
          {isCompleted && evt.payload.partial === true && (
            <div className="execution-step-error" role="status">
              Partial result
              {Array.isArray(evt.payload.failed_agent_ids) && evt.payload.failed_agent_ids.length > 0 && ` — failed agents: ${(evt.payload.failed_agent_ids as string[]).join(', ')}`}
              {Array.isArray(evt.payload.degraded) && (evt.payload.degraded as string[]).includes('synthesis_failed') && ' — final synthesis failed; showing raw contributions'}
            </div>
          )}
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
      <div className="execution-timeline-header"><span className="execution-timeline-title">Execution</span><span className="execution-timeline-id">#{steps[0].execution_id}</span>{onCancel && !steps.some(e => ['execution_completed', 'execution_failed', 'execution_cancelled'].includes(e.event_type)) && <button type="button" className="button-secondary panel-button-sm" onClick={onCancel}>Cancel</button>}</div>
      <div className="execution-timeline-steps">{steps.map(e => renderStep(e, getModelDisplayName, getAgentDisplayName))}</div>
    </div>
  );
}