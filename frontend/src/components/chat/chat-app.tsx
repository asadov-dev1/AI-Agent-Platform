'use client';

import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from 'react';
import { useRouter } from 'next/navigation';

import { AppShell } from '@/components/layout/app-shell';
import { useAuth } from '@/components/providers/auth-provider';
import { createConversation, listConversations } from '@/lib/api/conversations';
import { listMessages, sendMessage } from '@/lib/api/messages';
import { subscribeToMessageStream } from '@/lib/sse/message-stream';
import { getModels, getAgents } from '@/lib/api/catalog';
import { createSandbox, listSandboxes, getSandboxEvents, terminateSandbox } from '@/lib/api/sandbox';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { MessageItemComponent } from '@/components/chat/message-item';
import { ExecutionTimeline } from '@/components/chat/execution-timeline';
import { cancelExecution, decideApproval, listFiles } from '@/lib/api/platform';
import type { FileItem } from '@/types/platform';
import { listExecutionEvents } from '@/lib/api/executions';
import type { ConversationItem, MessageItem, ModelCatalogEntry, AgentCatalogEntry, ExecutionEventItem, SandboxItem, SandboxEventItem } from '@/types/api';

function mergeConversationList(existing: ConversationItem[], incoming: ConversationItem[]): ConversationItem[] {
  const next = new Map<number, ConversationItem>();
  for (const item of [...existing, ...incoming]) { next.set(item.id, item); }
  return Array.from(next.values()).sort((l, r) => r.id - l.id);
}

function mergeMessageMap(existing: Record<number, MessageItem>, incoming: MessageItem[]): Record<number, MessageItem> {
  const next = { ...existing };
  for (const item of incoming) { const p = next[item.id]; next[item.id] = { ...p, ...item, error: item.error ?? p?.error ?? null }; }
  return next;
}

function mergeExecutionEvents(existing: ExecutionEventItem[], incoming: ExecutionEventItem[]): ExecutionEventItem[] {
  // Sequences are per execution, so the identity of an event is the pair.
  const byId = new Map<string, ExecutionEventItem>();
  for (const item of [...existing, ...incoming]) { const key = `${item.execution_id}:${item.sequence}`; if (!byId.has(key)) byId.set(key, item); }
  return Array.from(byId.values()).sort((a, b) => a.execution_id - b.execution_id || a.sequence - b.sequence);
}

export function ChatApp({ initialConversationId }: { initialConversationId?: number | null }): ReactElement {
  const router = useRouter();
  const { isAuthenticated, status, requestAuthenticated, getAccessToken, refreshSession } = useAuth();
  const { selectedProjectId } = useWorkspaceProject();
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [conversations, setConversations] = useState<ConversationItem[]>([]);
  const [activeConversationId, setActiveConversationId] = useState<number | null>(initialConversationId ?? null);
  const [isLoadingConversations, setIsLoadingConversations] = useState(true);
  const [isLoadingMessages, setIsLoadingMessages] = useState(false);
  const [isSending, setIsSending] = useState(false);
  const [conversationError, setConversationError] = useState<string | null>(null);
  const [messageError, setMessageError] = useState<string | null>(null);
  const [sseError, setSseError] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [preferredModel, setPreferredModel] = useState('');
  const [preferredAgentId, setPreferredAgentId] = useState('');
  const [messageMap, setMessageMap] = useState<Record<number, MessageItem>>({});
  const [executionEvents, setExecutionEvents] = useState<ExecutionEventItem[]>([]);
  const [activeExecutionId, setActiveExecutionId] = useState<number | null>(null);
  const [projectFiles, setProjectFiles] = useState<FileItem[]>([]);
  const [attachedFileIds, setAttachedFileIds] = useState<number[]>([]);
  const loadMessagesControllerRef = useRef<AbortController | null>(null);
  const lastSequenceRef = useRef(0);
  const messageMapRef = useRef(messageMap);
  const executionIdRef = useRef<number | null>(null);
  const stopStreamRef = useRef<((() => void) & { updateReplayParams?: (executionId?: number, lastSequence?: number) => void }) | null>(null);
  useEffect(() => { messageMapRef.current = messageMap; }, [messageMap]);
  const [showScrollButton, setShowScrollButton] = useState(false);
  const [hasMoreConversations, setHasMoreConversations] = useState(true);
  const [models, setModels] = useState<ModelCatalogEntry[]>([]);
  const [agents, setAgents] = useState<AgentCatalogEntry[]>([]);
  const [isLoadingModels, setIsLoadingModels] = useState(false);
  const [isLoadingAgents, setIsLoadingAgents] = useState(false);

  // Sandbox execution state
  const [sandboxes, setSandboxes] = useState<SandboxItem[]>([]);
  const [activeSandboxId, setActiveSandboxId] = useState<number | null>(null);
  const [sandboxEvents, setSandboxEvents] = useState<SandboxEventItem[]>([]);
  const [sandboxError, setSandboxError] = useState<string | null>(null);
  const [isExecutingSandbox, setIsExecutingSandbox] = useState(false);
  const [sandboxCommand, setSandboxCommand] = useState('');
  const [sandboxRuntime, setSandboxRuntime] = useState<'python' | 'node'>('python');
  const [showSandboxPanel, setShowSandboxPanel] = useState(false);
  const [sandboxFiles, setSandboxFiles] = useState<Record<string, string>>({});
  const [sandboxEnvironment, setSandboxEnvironment] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!isAuthenticated) return;
    let mounted = true;
    async function loadCatalogs() {
      if (mounted) { setIsLoadingModels(true); setIsLoadingAgents(true); }
      try {
        const [m, a] = await Promise.all([getModels(requestAuthenticated), getAgents(requestAuthenticated)]);
        if (mounted) { setModels(m); setAgents(a); setIsLoadingModels(false); setIsLoadingAgents(false); }
      } catch { if (mounted) { setIsLoadingModels(false); setIsLoadingAgents(false); } }
    }
    loadCatalogs();
    return () => { mounted = false; };
  }, [isAuthenticated, requestAuthenticated]);

  // Files of the selected project that can be attached to a message.
  useEffect(() => {
    if (!isAuthenticated || !selectedProjectId) return;
    let cancelled = false;
    void listFiles(requestAuthenticated, selectedProjectId)
      .then((files) => { if (!cancelled) setProjectFiles(files.filter((f) => f.status === 'ready' && f.has_text)); })
      .catch(() => { if (!cancelled) setProjectFiles([]); });
    return () => { cancelled = true; };
  }, [isAuthenticated, requestAuthenticated, selectedProjectId]);

  const handleApproval = useCallback(async (approvalId: number, decision: 'approve' | 'reject') => {
    try { await decideApproval(requestAuthenticated, approvalId, decision); }
    catch (error) { setMessageError(error instanceof Error ? error.message : 'Could not record the decision.'); }
  }, [requestAuthenticated]);

  const handleCancel = useCallback(async () => {
    if (!activeExecutionId) return;
    try { await cancelExecution(requestAuthenticated, activeExecutionId); }
    catch (error) { setMessageError(error instanceof Error ? error.message : 'Could not cancel the execution.'); }
  }, [requestAuthenticated, activeExecutionId]);

  const modelSelect = isLoadingModels
    ? <select value={preferredModel} onChange={e => setPreferredModel(e.target.value)} className="field-control" disabled><option value="">Loading models…</option></select>
    : <select value={preferredModel} onChange={e => setPreferredModel(e.target.value)} aria-label="Preferred model"><option value="">Automatic</option>{models.map(m => <option key={m.model_id} value={m.model_id}>{m.display_name}</option>)}</select>;

  const agentSelect = isLoadingAgents
    ? <select value={preferredAgentId} onChange={e => setPreferredAgentId(e.target.value)} className="field-control" disabled><option value="">Loading agents…</option></select>
    : <select value={preferredAgentId} onChange={e => setPreferredAgentId(e.target.value)} aria-label="Preferred agent"><option value="">Automatic</option>{agents.map(a => <option key={a.agent_id} value={a.agent_id}>{a.display_name}</option>)}</select>;

  const getModelDisplayName = useCallback((id: string) => { const m = models.find(m => m.model_id === id); return m?.display_name ?? id; }, [models]);
  const getAgentDisplayName = useCallback((id: string) => { const a = agents.find(a => a.agent_id === id); return a?.display_name ?? id; }, [agents]);

  const scrollToBottom = useCallback(() => { const el = scrollRef.current; if (el) el.scrollTop = el.scrollHeight; }, []);

  const loadConversations = useCallback(async (reset = false) => {
    if (!isAuthenticated) return;
    setIsLoadingConversations(true); setConversationError(null);
    try {
      const page = await listConversations(requestAuthenticated, { beforeId: reset ? undefined : conversations[conversations.length - 1]?.id, limit: 20, projectId: selectedProjectId });
      const next = mergeConversationList(reset ? [] : conversations, page);
      setConversations(next); setHasMoreConversations(page.length === 20);
      if (reset && activeConversationId === null && window.location.pathname === '/chat' && next.length > 0) { setActiveConversationId(next[0].id); router.push(`/chat/${next[0].id}`); }
    } catch (e) { setConversationError(e instanceof Error ? e.message : 'Could not load conversations.'); }
    finally { setIsLoadingConversations(false); }
  }, [isAuthenticated, requestAuthenticated, activeConversationId, conversations, router, selectedProjectId]);

  const loadConversationsRef = useRef(loadConversations);
  useEffect(() => { loadConversationsRef.current = loadConversations; }, [loadConversations]);

  useEffect(() => { if (status === 'loading') return; if (!isAuthenticated) { router.replace('/login'); return; } const t = window.setTimeout(() => void loadConversationsRef.current(true), 0); return () => window.clearTimeout(t); }, [isAuthenticated, router, status]);

  const loadMessages = useCallback(async (cid: number) => {
    if (!isAuthenticated) return;
    // Abort any previous request to prevent stale responses from overwriting newer data
    loadMessagesControllerRef.current?.abort();
    const controller = new AbortController();
    loadMessagesControllerRef.current = controller;
    setIsLoadingMessages(true); setMessageError(null);
    try {
      const r = await listMessages(requestAuthenticated, { conversationId: cid, afterId: 0, limit: 100 }, controller.signal);
      // Only update state if this controller is still the current one and not aborted
      if (loadMessagesControllerRef.current !== controller || controller.signal.aborted) return;
      setMessageMap(mergeMessageMap({}, r));
      // Track any pending assistant message so the SSE stream can replay from its execution.
      const pending = r.find(m => m.conversation_id === cid && m.role === 'assistant' && m.status === 'pending');
      if (pending) {
        executionIdRef.current = pending.id;
        stopStreamRef.current?.updateReplayParams?.(pending.id, lastSequenceRef.current);
      }
      requestAnimationFrame(scrollToBottom);
      // Durable history: show the latest execution's recorded progress even
      // when it finished before this page was opened. Best effort -- the
      // messages themselves are already on screen.
      const latest = [...r].reverse().find(m => m.role === 'assistant');
      if (latest) {
        try {
          const history = await listExecutionEvents(requestAuthenticated, { executionId: latest.id }, controller.signal);
          if (loadMessagesControllerRef.current === controller && !controller.signal.aborted && history.length > 0) {
            setExecutionEvents(cur => mergeExecutionEvents(cur, history));
            setActiveExecutionId(latest.id);
          }
        } catch { /* history is optional; live events still arrive over SSE */ }
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') return;
      // Only set error if this controller is still current
      if (loadMessagesControllerRef.current === controller) {
        setMessageError(e instanceof Error ? e.message : 'Could not load messages.');
      }
    } finally {
      if (loadMessagesControllerRef.current === controller && !controller.signal.aborted) {
        setIsLoadingMessages(false);
      }
      // Only clear the ref if this controller is still the current one.
      if (loadMessagesControllerRef.current === controller) {
        loadMessagesControllerRef.current = null;
      }
    }
  }, [isAuthenticated, requestAuthenticated, scrollToBottom]);

  useEffect(() => {
    if (!activeConversationId || !isAuthenticated) return;

    // Reset sequence state for the new conversation.
    lastSequenceRef.current = 0;
    executionIdRef.current = null;

    const pendingMessage = Object.values(messageMapRef.current).find(m => m.conversation_id === activeConversationId && m.role === 'assistant' && m.status === 'pending');
    if (pendingMessage) {
      executionIdRef.current = pendingMessage.id;
    }
    const timer = window.setTimeout(() => { 
      setMessageMap({}); 
      setExecutionEvents([]); 
      void loadMessages(activeConversationId); 
    }, 0);
    const stopStream = subscribeToMessageStream({
      conversationId: activeConversationId, getAccessToken, refreshSession,
      executionId: executionIdRef.current ?? undefined,
      lastSequence: lastSequenceRef.current,
      onMessage: (msg) => setMessageMap(cur => mergeMessageMap(cur, [msg])),
      onExecutionEvent: (evt) => { 
        setExecutionEvents(cur => mergeExecutionEvents(cur, [evt])); 
        setActiveExecutionId(evt.execution_id);
        // Case A: First execution ID discovery (null -> valid, or execution ID change)
        // Replay from sequence 0 to avoid losing any persisted execution events.
        // Case B: Existing execution ID — preserve actual event sequence for resume.
        const isFirstDiscovery = executionIdRef.current === null || executionIdRef.current !== evt.execution_id;
        lastSequenceRef.current = evt.sequence;
        executionIdRef.current = evt.execution_id;
        const replaySequence = isFirstDiscovery ? 0 : evt.sequence;
        stopStreamRef.current?.updateReplayParams?.(evt.execution_id, replaySequence);
      },
      onError: (err) => setSseError(err.message || 'Realtime updates were interrupted.'),
      onOpen: () => { setSseError(null); },
    });
    stopStreamRef.current = stopStream;
    return () => { 
      window.clearTimeout(timer); 
      stopStream();
      loadMessagesControllerRef.current?.abort();
    };
  }, [getAccessToken, refreshSession, activeConversationId, isAuthenticated, loadMessages]);

  const activeMessages = useMemo(() => Object.values(messageMap).sort((a, b) => a.id - b.id), [messageMap]);

  useEffect(() => { if (!activeMessages.length) return; if (showScrollButton) return; requestAnimationFrame(scrollToBottom); }, [activeMessages, scrollToBottom, showScrollButton]);

  const createNewConversation = useCallback(async () => {
    if (!isAuthenticated) return;
    try { const conv = await createConversation(requestAuthenticated, { title: null, projectId: selectedProjectId }); setConversations(c => mergeConversationList(c, [conv])); setActiveConversationId(conv.id); router.push(`/chat/${conv.id}`); } catch (e) { setConversationError(e instanceof Error ? e.message : 'Could not create conversation.'); }
  }, [isAuthenticated, requestAuthenticated, router, selectedProjectId]);

  const loadSandboxes = useCallback(async () => {
    if (!selectedProjectId) return;
    try { const data = await listSandboxes(requestAuthenticated, { projectId: selectedProjectId, limit: 20 }); setSandboxes(data); }
    catch (error) { console.error('Failed to load sandboxes:', error); }
  }, [requestAuthenticated, selectedProjectId]);

  const executeSandbox = useCallback(async () => {
    if (!isAuthenticated || !selectedProjectId || !sandboxCommand.trim()) return;
    setIsExecutingSandbox(true); setSandboxError(null);
    try {
      const sandbox = await createSandbox(requestAuthenticated, { runtime: sandboxRuntime, command: sandboxCommand.trim(), files: sandboxFiles, environment: sandboxEnvironment, conversationId: activeConversationId, timeoutSeconds: 30, maxOutputBytes: 1024 * 1024 }, selectedProjectId);
      setSandboxes(c => [sandbox, ...c]); setActiveSandboxId(sandbox.id); setShowSandboxPanel(false); setSandboxCommand(''); setSandboxFiles({}); setSandboxEnvironment({});
    } catch (error) { setSandboxError(error instanceof Error ? error.message : 'Could not execute sandbox.'); }
    finally { setIsExecutingSandbox(false); }
  }, [isAuthenticated, requestAuthenticated, selectedProjectId, sandboxRuntime, sandboxCommand, sandboxFiles, sandboxEnvironment, activeConversationId]);

  const loadSandboxEvents = useCallback(async (sandboxId: number) => {
    try { const events = await getSandboxEvents(requestAuthenticated, sandboxId, { afterSequence: 0, limit: 100 }); setSandboxEvents(events); } catch (error) { console.error('Failed to load sandbox events:', error); }
  }, [requestAuthenticated]);

  const handleSandboxSelect = useCallback((sandboxId: number) => { setActiveSandboxId(sandboxId); loadSandboxEvents(sandboxId); }, [loadSandboxEvents]);

  const handleTerminateSandbox = useCallback(async (sandboxId: number) => {
    try { const t = await terminateSandbox(requestAuthenticated, sandboxId); setSandboxes(c => c.map(s => s.id === sandboxId ? t : s)); if (activeSandboxId === sandboxId) { setActiveSandboxId(null); setSandboxEvents([]); } } catch (error) { setSandboxError(error instanceof Error ? error.message : 'Could not terminate sandbox.'); }
  }, [requestAuthenticated, activeSandboxId]);

  const handleSend = useCallback(async () => {
    if (!isAuthenticated || !activeConversationId) return;
    const trimmed = draft.trim(); if (!trimmed) return;
    setIsSending(true); setMessageError(null);
    let optimisticId: number;
    try {
      // Optimistically add the user message so it appears immediately.
      optimisticId = -Date.now();
      const optimisticUserMessage: MessageItem = {
        id: optimisticId,
        conversation_id: activeConversationId,
        role: 'user',
        content: trimmed,
        status: 'completed',
        selected_agent_id: null,
        selected_model: null,
        created_at: new Date().toISOString(),
        error: null,
      };
      setMessageMap(c => mergeMessageMap(c, [optimisticUserMessage]));
      await sendMessage(requestAuthenticated, { conversationId: activeConversationId, content: trimmed, preferredAgentId: preferredAgentId.trim() || null, preferredModel: preferredModel.trim() || null, fileIds: attachedFileIds });
      // Replace the optimistic user message with real persisted messages from the backend.
      await loadMessages(activeConversationId);
      setDraft(''); setPreferredAgentId(''); setPreferredModel(''); setAttachedFileIds([]); requestAnimationFrame(scrollToBottom);
    } catch (error) {
      // Remove the optimistic user message since the API call failed -- it was never persisted.
      setMessageMap(c => { const next = { ...c }; delete next[optimisticId]; return next; });
      setMessageError(error instanceof Error ? error.message : 'Could not send the message.');
    }
    finally { setIsSending(false); }
  }, [isAuthenticated, requestAuthenticated, activeConversationId, draft, preferredAgentId, preferredModel, attachedFileIds, scrollToBottom, loadMessages]);

  const retryMessage = useCallback(async (assistantMessageId: number) => {
    // Recover the ORIGINAL user prompt from the persisted message map.
    // Only consider real messages (positive IDs); optimistic messages
    // (negative IDs) are temporary and are replaced by loadMessages.
    const userMessages = Object.values(messageMapRef.current).filter(
      m => m.role === 'user' && m.conversation_id === activeConversationId && m.id > 0 && m.id < assistantMessageId
    );
    userMessages.sort((a, b) => b.id - a.id);
    const originalContent = userMessages[0]?.content;

    if (originalContent === undefined || originalContent === null) {
      setMessageError('Cannot retry: original message not found.');
      return;
    }
    if (!isAuthenticated || !activeConversationId) return;
    setIsSending(true); setMessageError(null);
    let optimisticId: number;
    try {
      // Optimistically add the user message for the retry.
      optimisticId = -Date.now();
      const optimisticUserMessage: MessageItem = {
        id: optimisticId,
        conversation_id: activeConversationId,
        role: 'user',
        content: originalContent,
        status: 'completed',
        selected_agent_id: null,
        selected_model: null,
        created_at: new Date().toISOString(),
        error: null,
      };
      setMessageMap(c => mergeMessageMap(c, [optimisticUserMessage]));
      await sendMessage(requestAuthenticated, { conversationId: activeConversationId, content: originalContent, preferredAgentId: preferredAgentId.trim() || null, preferredModel: preferredModel.trim() || null });
      // Replace optimistic messages with real persisted messages.
      await loadMessages(activeConversationId);
      requestAnimationFrame(scrollToBottom);
    } catch (error) {
      setMessageMap(c => { const next = { ...c }; delete next[optimisticId]; return next; });
      setMessageError(error instanceof Error ? error.message : 'Could not retry the message.');
    }
    finally { setIsSending(false); }
  }, [isAuthenticated, requestAuthenticated, activeConversationId, preferredAgentId, preferredModel, scrollToBottom, loadMessages]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void handleSend(); } };

  const visibleConversation = conversations.find(c => c.id === activeConversationId) ?? null;

  return (
    <AppShell>
      <div className="chat-layout">
        <aside className="conversation-panel" aria-label="Conversations">
          <div className="conversation-panel-head">
            <h2 className="conversation-panel-title">Conversations</h2>
            <button type="button" onClick={() => void createNewConversation()} className="button-primary new-chat-button">New chat</button>
          </div>
          <div className="conversation-list">
            {isLoadingConversations ? (
              <div className="loading-state">Loading conversations…</div>
            ) : conversationError ? (
              <div className="state-error">{conversationError}</div>
            ) : conversations.length === 0 ? (
              <div className="empty-state conversation-empty">No conversations yet. Start a new chat to begin.</div>
            ) : (
              conversations.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  aria-current={activeConversationId === c.id ? 'true' : undefined}
                  onClick={() => { setActiveConversationId(c.id); router.push(`/chat/${c.id}`); }}
                  className={`conversation-row ${activeConversationId === c.id ? 'conversation-row-active' : ''}`}
                >
                  <div className="conversation-row-main">
                    <span>{c.title ?? 'Untitled conversation'}</span>
                    <span className="conversation-row-id">#{c.id}</span>
                  </div>
                  <p className="conversation-row-date">{new Date(c.created_at).toLocaleString()}</p>
                </button>
              ))
            )}
          </div>
          {conversations.length > 0 && (
            <div className="mt-4">
              <button
                type="button"
                onClick={() => void loadConversations(false)}
                disabled={isLoadingConversations || !hasMoreConversations}
                className="button-quiet pagination-button"
              >
                {isLoadingConversations ? 'Loading…' : hasMoreConversations ? 'Load older conversations' : 'No more conversations'}
              </button>
            </div>
          )}
        </aside>

        <div className="chat-main">
          <div className="active-conversation-header">
            <div className="active-conversation-header-content">
              <p className="eyebrow">Active conversation</p>
              <h2 className="active-conversation-title">
                {visibleConversation?.title ?? (activeConversationId ? 'Untitled conversation' : 'Select a conversation')}
              </h2>
            </div>
            <button
              type="button"
              onClick={() => setShowSandboxPanel(!showSandboxPanel)}
              className={`button-secondary sandbox-toggle-button ${showSandboxPanel ? 'active' : ''}`}
              aria-expanded={showSandboxPanel}
              aria-label={showSandboxPanel ? 'Close sandbox panel' : 'Open sandbox panel'}
              disabled={!selectedProjectId}
            >
              <span className="sandbox-toggle-icon" aria-hidden="true">▣</span>
              <span>Sandbox</span>
            </button>
          </div>

          {activeExecutionId && executionEvents.length > 0 && (
            <ExecutionTimeline
              events={executionEvents.filter(e => e.execution_id === activeExecutionId)}
              getModelDisplayName={getModelDisplayName}
              getAgentDisplayName={getAgentDisplayName}
              onDecideApproval={(id, decision) => void handleApproval(id, decision)}
              onCancel={() => void handleCancel()}
            />
          )}

          <div className="flex min-h-0 flex-1 flex-col">
            <div ref={scrollRef} className="message-scroll">
              <div className="message-content space-y-4">
                {isLoadingMessages ? (
                  <div className="loading-state">Loading messages…</div>
                ) : messageError ? (
                  <div className="state-error">{messageError}</div>
                ) : activeMessages.length === 0 ? (
                  <div className="message-empty">
                    <div>
                      <p className="message-empty-title">Start the conversation</p>
                      <p className="message-empty-copy">Send a prompt to kick off the task.</p>
                    </div>
                  </div>
                ) : (
                  activeMessages.map((m) => (
                    <MessageItemComponent
                      key={m.id}
                      message={m}
                      getModelDisplayName={getModelDisplayName}
                      getAgentDisplayName={getAgentDisplayName}
                      onRetry={m.role === 'assistant' && m.status === 'failed' ? (assistantId: number) => void retryMessage(assistantId) : undefined}
                    />
                  ))
                )}
                {sseError && <div className="state-warning" role="alert">{sseError}</div>}
                {showScrollButton && activeMessages.length > 0 && (
                  <button
                    type="button"
                    onClick={scrollToBottom}
                    className="button-secondary scroll-bottom-button"
                  >
                    Scroll to bottom
                  </button>
                )}
              </div>
            </div>
          </div>

          <div className="composer-panel">
            <div className="composer-inner">
              <div className="composer-options">
                <div className="field-label">Preferred model</div>
                {modelSelect}
                <div className="field-label">Preferred agent</div>
                {agentSelect}
                {selectedProjectId && projectFiles.length > 0 && (
                  <fieldset className="panel-stack">
                    <legend className="field-label">Attach project files</legend>
                    {projectFiles.map((f) => (
                      <label key={f.id} className="panel-row">
                        <input
                          type="checkbox"
                          checked={attachedFileIds.includes(f.id)}
                          onChange={() => setAttachedFileIds((ids) => ids.includes(f.id) ? ids.filter((i) => i !== f.id) : [...ids, f.id].slice(0, 5))}
                        />
                        <span>{f.filename}</span>
                      </label>
                    ))}
                  </fieldset>
                )}
                <textarea
                  value={draft}
                  onKeyDown={onKeyDown}
                  onChange={(e) => setDraft(e.target.value)}
                  maxLength={8000}
                  rows={4}
                  className="field-control composer-textarea"
                  placeholder="Describe the task for the agent…"
                  aria-label="Message input"
                />
                <div className="composer-footer">
                  <div>{draft.length}/8000</div>
                  <button
                    type="button"
                    onClick={handleSend}
                    disabled={isSending || !draft.trim()}
                    className="button-primary send-button"
                  >
                    {isSending ? 'Sending…' : 'Send message'}
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </AppShell>
  );
}