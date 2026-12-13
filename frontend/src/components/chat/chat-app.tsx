'use client';

import { GetStarted } from '@/components/chat/get-started';
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from 'react';
import { useRouter } from 'next/navigation';

import { AppShell } from '@/components/layout/app-shell';
import { useAuth } from '@/components/providers/auth-provider';
import Link from 'next/link';
import { createConversation, deleteConversation, getConversation, listConversations, renameConversation } from '@/lib/api/conversations';
import { getProject } from '@/lib/api/workspaces';
import { listMessages, sendMessage } from '@/lib/api/messages';
import { subscribeToMessageStream } from '@/lib/sse/message-stream';
import { mergeStreamingReplies, type StreamingReply } from '@/lib/sse/reply-stream';
import { useChatCatalogs } from '@/lib/use-chat-catalogs';
import { createSandbox, listSandboxes, getSandboxEvents, terminateSandbox } from '@/lib/api/sandbox';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { MessageItemComponent } from '@/components/chat/message-item';
import { ExecutionTimeline } from '@/components/chat/execution-timeline';
import { cancelExecution, decideApproval, listFiles, uploadFile } from '@/lib/api/platform';
import { getMediaCapabilities, synthesizeSpeech, transcribeClip, type MediaCapabilities } from '@/lib/api/media';
import { useSpeechPlayback, useVoiceRecorder } from '@/components/chat/use-voice';
import { MediaPrivacy, MediaTools } from '@/components/chat/media-tools';
import type { FileItem } from '@/types/platform';
import { listExecutionEvents } from '@/lib/api/executions';
import type { ConversationItem, MessageItem, ExecutionEventItem, ProjectItem, SandboxItem, SandboxEventItem } from '@/types/api';

const PROVIDER_LABELS: Record<string, string> = { openrouter: 'OpenRouter', groq: 'Groq' };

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
  const { selectedProjectId, setSelectedProjectId } = useWorkspaceProject();
  const [loadedProject, setLoadedProject] = useState<ProjectItem | null>(null);
  const activeProject = loadedProject && loadedProject.id === selectedProjectId ? loadedProject : null;
  // Project of the open conversation once known (undefined = not yet known).
  const activeConversationProjectRef = useRef<number | null | undefined>(undefined);
  const loadSeqRef = useRef(0);
  const lastProjectIdRef = useRef<number | null>(selectedProjectId);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [conversations, setConversations] = useState<ConversationItem[]>([]);
  const [editingConversationId, setEditingConversationId] = useState<number | null>(null);
  const [editingTitle, setEditingTitle] = useState('');
  const [conversationActionBusy, setConversationActionBusy] = useState<number | null>(null);
  const [conversationActionError, setConversationActionError] = useState<string | null>(null);
  const [activeConversationId, setActiveConversationId] = useState<number | null>(initialConversationId ?? null);
  const [isLoadingConversations, setIsLoadingConversations] = useState(true);
  const [isLoadingMessages, setIsLoadingMessages] = useState(false);
  const [isSending, setIsSending] = useState(false);
  const [conversationError, setConversationError] = useState<string | null>(null);
  const [messageError, setMessageError] = useState<string | null>(null);
  const [sseError, setSseError] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [conversationFilter, setConversationFilter] = useState('');
  const [showConversations, setShowConversations] = useState(false);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const [preferredModel, setPreferredModel] = useState('');
  const [preferredAgentId, setPreferredAgentId] = useState('');
  const [messageMap, setMessageMap] = useState<Record<number, MessageItem>>({});
  const [executionEvents, setExecutionEvents] = useState<ExecutionEventItem[]>([]);
  // Reply text streamed so far, by execution id (== assistant message id).
  const [streamingReplies, setStreamingReplies] = useState<Record<number, StreamingReply>>({});
  const [activeExecutionId, setActiveExecutionId] = useState<number | null>(null);
  const [projectFiles, setProjectFiles] = useState<FileItem[]>([]);
  const [attachedFileIds, setAttachedFileIds] = useState<number[]>([]);
  const [mediaCaps, setMediaCaps] = useState<MediaCapabilities | null>(null);
  const [voiceMode, setVoiceMode] = useState(false);
  const [uploadingMedia, setUploadingMedia] = useState(false);
  const [pendingMedia, setPendingMedia] = useState<FileItem[]>([]);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const voiceModeRef = useRef(false);
  const lastSpokenId = useRef(0);
  const loadMessagesControllerRef = useRef<AbortController | null>(null);
  const lastSequenceRef = useRef(0);
  const messageMapRef = useRef(messageMap);
  const executionIdRef = useRef<number | null>(null);
  const stopStreamRef = useRef<((() => void) & { updateReplayParams?: (executionId?: number, lastSequence?: number) => void }) | null>(null);
  useEffect(() => { messageMapRef.current = messageMap; }, [messageMap]);
  const [showScrollButton, setShowScrollButton] = useState(false);
  const [hasMoreConversations, setHasMoreConversations] = useState(true);
  const { models, agents, isLoading: isLoadingCatalogs } = useChatCatalogs();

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


  // Files of the selected project that can be attached to a message.
  useEffect(() => {
    if (!isAuthenticated || !selectedProjectId) return;
    let cancelled = false;
    void listFiles(requestAuthenticated, selectedProjectId)
      .then((files) => { if (!cancelled) setProjectFiles(files.filter((f) => f.status === 'ready' && f.has_text)); })
      .catch(() => { if (!cancelled) setProjectFiles([]); });
    return () => { cancelled = true; };
  }, [isAuthenticated, requestAuthenticated, selectedProjectId]);

  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    void getMediaCapabilities(requestAuthenticated).then((c) => { if (!cancelled) setMediaCaps(c); }).catch(() => { if (!cancelled) setMediaCaps(null); });
    return () => { cancelled = true; };
  }, [isAuthenticated, requestAuthenticated]);

  // Uploaded media is analysed in the background: poll until each file is
  // ready (then attach it automatically) or failed (then show why).
  useEffect(() => {
    if (!selectedProjectId || !pendingMedia.some((f) => f.status === 'uploaded' || f.status === 'processing')) return;
    const timer = setInterval(() => {
      void listFiles(requestAuthenticated, selectedProjectId).then((files) => {
        const byId = new Map(files.map((f) => [f.id, f]));
        setPendingMedia((current) => current.map((f) => byId.get(f.id) ?? f).filter((f) => !(f.status === 'ready')));
        const ready = files.filter((f) => pendingMedia.some((p) => p.id === f.id) && f.status === 'ready' && f.has_text);
        if (ready.length) {
          setProjectFiles(files.filter((f) => f.status === 'ready' && f.has_text));
          setAttachedFileIds((ids) => [...new Set([...ids, ...ready.map((f) => f.id)])].slice(0, 5));
        }
      }).catch(() => undefined);
    }, 3000);
    return () => clearInterval(timer);
  }, [pendingMedia, selectedProjectId, requestAuthenticated]);

  const handleMediaUpload = useCallback(async (file: File) => {
    if (!selectedProjectId) return;
    setUploadingMedia(true); setMediaError(null);
    try { const uploaded = await uploadFile(requestAuthenticated, selectedProjectId, file); setPendingMedia((c) => [...c, uploaded]); }
    catch (error) { setMediaError(error instanceof Error ? error.message : 'Could not upload the file.'); }
    finally { setUploadingMedia(false); }
  }, [requestAuthenticated, selectedProjectId]);

  const speech = useSpeechPlayback((text, signal) => synthesizeSpeech(getAccessToken(), text, signal));
  const sendRef = useRef<(override?: string) => Promise<void>>(async () => undefined);
  const recorder = useVoiceRecorder({
    transcribe: async (clip) => (await transcribeClip(requestAuthenticated, clip)).text,
    onText: (text) => { if (voiceModeRef.current) void sendRef.current(text); else setDraft((d) => (d ? `${d} ${text}` : text)); },
    maxSeconds: mediaCaps?.max_voice_clip_seconds ?? 60,
    autoStopSilenceMs: voiceMode ? 1500 : undefined,
  });

  const toggleVoiceMode = useCallback(() => {
    if (voiceModeRef.current) { voiceModeRef.current = false; setVoiceMode(false); recorder.cancel(); speech.stop(); return; }
    const latestAssistant = Object.values(messageMapRef.current).filter((m) => m.role === 'assistant').reduce((max, m) => Math.max(max, m.id), 0);
    lastSpokenId.current = latestAssistant; // only new replies are read aloud
    voiceModeRef.current = true; setVoiceMode(true); void recorder.start();
  }, [recorder, speech]);

  const handleApproval = useCallback(async (approvalId: number, decision: 'approve' | 'reject') => {
    try { await decideApproval(requestAuthenticated, approvalId, decision); }
    catch (error) { setMessageError(error instanceof Error ? error.message : 'Could not record the decision.'); }
  }, [requestAuthenticated]);

  const handleCancel = useCallback(async () => {
    if (!activeExecutionId) return;
    try { await cancelExecution(requestAuthenticated, activeExecutionId); }
    catch (error) { setMessageError(error instanceof Error ? error.message : 'Could not cancel the execution.'); }
  }, [requestAuthenticated, activeExecutionId]);

  // One stable element each: swapping in a separate "Loading…" select remounted it (flicker, lost focus).
  const getModelDisplayName = useCallback((id: string) => { const m = models.find(m => m.model_id === id); return m?.display_name ?? id; }, [models]);
  const getAgentDisplayName = useCallback((id: string) => { const a = agents.find(a => a.agent_id === id); return a?.display_name ?? id; }, [agents]);
  const modelSelect = <select value={preferredModel} onChange={e => setPreferredModel(e.target.value)} className="composer-select" aria-label="Preferred model" disabled={isLoadingCatalogs} aria-busy={isLoadingCatalogs}><option value="">{isLoadingCatalogs ? 'Loading models…' : activeProject?.default_model ? `Project default (${getModelDisplayName(activeProject.default_model)})` : 'Auto model'}</option>{Array.from(new Set(models.map(m => m.provider ?? 'openrouter'))).map(provider => <optgroup key={provider} label={PROVIDER_LABELS[provider] ?? provider}>{models.filter(m => (m.provider ?? 'openrouter') === provider).map(m => <option key={m.model_id} value={m.model_id} title={m.input_per_token_usd == null ? 'Pricing not configured' : undefined}>{m.display_name}</option>)}</optgroup>)}</select>;

  const agentSelect = <select value={preferredAgentId} onChange={e => setPreferredAgentId(e.target.value)} className="composer-select" aria-label="Preferred agent" disabled={isLoadingCatalogs} aria-busy={isLoadingCatalogs}><option value="">{isLoadingCatalogs ? 'Loading agents…' : activeProject?.default_agent_id ? `Project default (${getAgentDisplayName(activeProject.default_agent_id)})` : 'Any agent'}</option>{agents.map(a => <option key={a.agent_id} value={a.agent_id}>{a.display_name}</option>)}</select>;


  const scrollToBottom = useCallback(() => { const el = scrollRef.current; if (el) el.scrollTop = el.scrollHeight; }, []);

  const loadConversations = useCallback(async (reset = false) => {
    if (!isAuthenticated) return;
    setIsLoadingConversations(true); setConversationError(null);
    // Switching projects can overlap loads: only the newest one applies.
    const seq = ++loadSeqRef.current;
    try {
      const page = await listConversations(requestAuthenticated, { beforeId: reset ? undefined : conversations[conversations.length - 1]?.id, limit: 20, projectId: selectedProjectId });
      if (seq !== loadSeqRef.current) return;
      const next = mergeConversationList(reset ? [] : conversations, page);
      setConversations(next); setHasMoreConversations(page.length === 20);
      // Auto-open the newest conversation in place: state only, the URL
      // stays /chat (a reload opens the newest again). Any URL change here
      // -- router.push, or even the router-integrated history.replaceState --
      // runs while a navigation the user already started (a sidebar link
      // clicked while this list was loading) may still be in flight, and
      // the App Router then drops that navigation. Explicit selection still
      // navigates to /chat/<id>.
      if (reset && activeConversationId === null && window.location.pathname === '/chat' && next.length > 0) setActiveConversationId(next[0].id);
    } catch (e) { if (seq === loadSeqRef.current) setConversationError(e instanceof Error ? e.message : 'Could not load conversations.'); }
    finally { if (seq === loadSeqRef.current) setIsLoadingConversations(false); }
  }, [isAuthenticated, requestAuthenticated, activeConversationId, conversations, selectedProjectId]);

  const loadConversationsRef = useRef(loadConversations);
  useEffect(() => { loadConversationsRef.current = loadConversations; }, [loadConversations]);

  // The active project's context and agent configuration (shown in the
  // header and as the composer's defaults; the server applies them).
  useEffect(() => {
    if (!isAuthenticated || !selectedProjectId) return;
    let cancelled = false;
    void getProject(requestAuthenticated, selectedProjectId)
      .then((p) => { if (!cancelled) setLoadedProject(p); })
      .catch(() => { if (!cancelled) setLoadedProject(null); });
    return () => { cancelled = true; };
  // requestAuthenticated changes on token refresh; the project does not.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated, selectedProjectId]);

  // Opening a chat (also by link) makes its project the active one, so the
  // list, files, sandbox and agent defaults all follow the conversation.
  useEffect(() => {
    activeConversationProjectRef.current = undefined;
    if (!isAuthenticated || activeConversationId === null) return;
    let cancelled = false;
    const apply = (conv: ConversationItem) => {
      if (cancelled) return;
      activeConversationProjectRef.current = conv.project_id;
      if (conv.project_id !== null) setSelectedProjectId(conv.project_id);
    };
    const known = conversations.find((c) => c.id === activeConversationId);
    if (known) apply(known);
    else void getConversation(requestAuthenticated, activeConversationId).then(apply).catch(() => { /* messages load reports errors */ });
    return () => { cancelled = true; };
  // Runs per opened conversation only.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated, activeConversationId]);

  // Switching project (sidebar or workspaces page) re-scopes the chat list;
  // a conversation from another project is closed rather than shown under it.
  useEffect(() => {
    if (lastProjectIdRef.current === selectedProjectId) return;
    lastProjectIdRef.current = selectedProjectId;
    if (!isAuthenticated) return;
    const openProject = activeConversationProjectRef.current;
    const t = window.setTimeout(() => {
      if (openProject !== undefined && selectedProjectId !== null && openProject !== selectedProjectId) {
        setActiveConversationId(null); setMessageMap({}); setExecutionEvents([]); setActiveExecutionId(null);
        if (window.location.pathname !== '/chat') router.replace('/chat');
      }
      setAttachedFileIds([]);
      void loadConversationsRef.current(true);
    }, 0);
    return () => window.clearTimeout(t);
  }, [isAuthenticated, selectedProjectId, router]);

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
      setStreamingReplies({}); 
      void loadMessages(activeConversationId); 
    }, 0);
    const stopStream = subscribeToMessageStream({
      conversationId: activeConversationId, getAccessToken, refreshSession,
      executionId: executionIdRef.current ?? undefined,
      lastSequence: lastSequenceRef.current,
      onMessage: (msg) => {
        setMessageMap(cur => mergeMessageMap(cur, [msg]));
        // The persisted message is authoritative once it leaves pending.
        if (msg.status !== 'pending') {
          setStreamingReplies(cur => { if (!(msg.id in cur)) return cur; const next = { ...cur }; delete next[msg.id]; return next; });
        }
      },
      onReplyDelta: (delta) => setStreamingReplies(cur => mergeStreamingReplies(cur, delta)),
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

  // Voice mode: read each new completed reply aloud, then listen again.
  useEffect(() => {
    if (!voiceMode) return;
    const reply = [...activeMessages].reverse().find((m) => m.role === 'assistant' && m.id > 0);
    if (!reply || reply.id <= lastSpokenId.current) return;
    if (reply.status === 'failed') { lastSpokenId.current = reply.id; void recorder.start(); return; }
    if (reply.status !== 'completed' || !reply.content) return;
    lastSpokenId.current = reply.id;
    void speech.play(reply.content).then(() => { if (voiceModeRef.current) void recorder.start(); });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeMessages, voiceMode]);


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

  const handleSend = useCallback(async (override?: string) => {
    if (!isAuthenticated || !activeConversationId) return;
    const trimmed = (override ?? draft).trim(); if (!trimmed) return;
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
      // Agent/model choices stay selected for the next message; draft and attachments reset.
      setDraft(''); setAttachedFileIds([]); if (composerRef.current) composerRef.current.style.height = '';
      requestAnimationFrame(scrollToBottom);
    } catch (error) {
      // Remove the optimistic user message since the API call failed -- it was never persisted.
      setMessageMap(c => { const next = { ...c }; delete next[optimisticId]; return next; });
      setMessageError(error instanceof Error ? error.message : 'Could not send the message.');
    }
    finally { setIsSending(false); }
  }, [isAuthenticated, requestAuthenticated, activeConversationId, draft, preferredAgentId, preferredModel, attachedFileIds, scrollToBottom, loadMessages]);
  useEffect(() => { sendRef.current = handleSend; }, [handleSend]);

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

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void handleSend(); } };

  const submitRename = async (id: number) => {
    const title = editingTitle.trim();
    setConversationActionBusy(id);
    setConversationActionError(null);
    try {
      const updated = await renameConversation(requestAuthenticated, id, title.length > 0 ? title : null);
      setConversations(cs => cs.map(c => (c.id === id ? updated : c)));
      setEditingConversationId(null);
    } catch (e) { setConversationActionError(e instanceof Error ? e.message : 'Could not rename conversation.'); }
    finally { setConversationActionBusy(null); }
  };

  const removeConversation = async (c: ConversationItem) => {
    if (!window.confirm(`Delete “${c.title ?? 'Untitled conversation'}” and all its messages? This cannot be undone.`)) return;
    setConversationActionBusy(c.id);
    setConversationActionError(null);
    try {
      await deleteConversation(requestAuthenticated, c.id);
      setConversations(cs => cs.filter(x => x.id !== c.id));
      if (activeConversationId === c.id) { setActiveConversationId(null); router.push('/chat'); }
    } catch (e) { setConversationActionError(e instanceof Error ? e.message : 'Could not delete conversation.'); }
    finally { setConversationActionBusy(null); }
  };

  const visibleConversation = conversations.find(c => c.id === activeConversationId) ?? null;
  const filterText = conversationFilter.trim().toLowerCase();
  const shownConversations = filterText
    ? conversations.filter((c) => (c.title ?? 'Untitled conversation').toLowerCase().includes(filterText) || String(c.id) === filterText.replace(/^#/, ''))
    : conversations;

  return (
    <AppShell>
      <div className="chat-layout">
        <aside id="conversation-panel" className={`conversation-panel ${showConversations ? 'conversation-panel-open' : ''}`} aria-label="Conversations">
          <div className="conversation-panel-head">
            <h2 className="conversation-panel-title">Conversations</h2>
            <button type="button" onClick={() => void createNewConversation()} className="button-primary new-chat-button">New chat</button>
          </div>
          {conversations.length > 0 ? (
            <input type="search" className="conversation-search" value={conversationFilter}
              onChange={(e) => setConversationFilter(e.target.value)}
              placeholder="Search loaded conversations" aria-label="Search conversations" />
          ) : null}
          <div className="conversation-list">
            {conversationActionError && <div className="state-error" role="alert">{conversationActionError}</div>}
            {isLoadingConversations && conversations.length === 0 ? (
              <div className="loading-state">Loading conversations…</div>
            ) : conversationError ? (
              <div className="state-error">{conversationError}</div>
            ) : conversations.length === 0 ? (
              <div className="empty-state conversation-empty">No conversations yet. Start a new chat to begin.</div>
            ) : shownConversations.length === 0 ? (
              <div className="empty-state conversation-empty">No loaded conversation matches “{conversationFilter}”.</div>
            ) : (
              shownConversations.map((c) => editingConversationId === c.id ? (
                <form key={c.id} className="conversation-row conversation-row-editing"
                  onSubmit={(e) => { e.preventDefault(); void submitRename(c.id); }}>
                  <input className="input" autoFocus value={editingTitle} maxLength={255}
                    aria-label="Conversation title" onChange={(e) => setEditingTitle(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Escape') setEditingConversationId(null); }} />
                  <div className="conversation-row-actions">
                    <button type="submit" className="button-quiet" disabled={conversationActionBusy === c.id}>Save</button>
                    <button type="button" className="button-quiet" onClick={() => setEditingConversationId(null)}>Cancel</button>
                  </div>
                </form>
              ) : (
                <div key={c.id} className="conversation-row-wrap">
                <button
                  key={c.id}
                  type="button"
                  aria-current={activeConversationId === c.id ? 'true' : undefined}
                  onClick={() => { setActiveConversationId(c.id); setShowConversations(false); router.push(`/chat/${c.id}`); }}
                  className={`conversation-row ${activeConversationId === c.id ? 'conversation-row-active' : ''}`}
                >
                  <div className="conversation-row-main">
                    <span>{c.title ?? 'Untitled conversation'}</span>
                    <span className="conversation-row-id">#{c.id}</span>
                  </div>
                  <p className="conversation-row-date" suppressHydrationWarning>{new Date(c.created_at).toLocaleString()}</p>
                </button>
                <div className="conversation-row-actions">
                  <button type="button" className="button-quiet" disabled={conversationActionBusy === c.id}
                    aria-label={`Rename ${c.title ?? 'untitled conversation'}`}
                    onClick={() => { setEditingConversationId(c.id); setEditingTitle(c.title ?? ''); }}>Rename</button>
                  <button type="button" className="button-quiet" disabled={conversationActionBusy === c.id}
                    aria-label={`Delete ${c.title ?? 'untitled conversation'}`}
                    onClick={() => void removeConversation(c)}>Delete</button>
                </div>
                </div>
              ))
            )}
          </div>
          {conversations.length > 0 && (
            <div className="conversation-more">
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
            <button type="button" className="button-quiet conversations-toggle" aria-expanded={showConversations}
              aria-controls="conversation-panel" onClick={() => setShowConversations((v) => !v)}>
              {showConversations ? 'Hide chats' : `Chats${conversations.length ? ` (${conversations.length})` : ''}`}
            </button>
            <div className="active-conversation-header-content">
              <p className="eyebrow">
                {activeProject ? (
                  <>Project: <Link href="/workspaces" title="Project settings and agent setup">{activeProject.name}</Link>{activeProject.instructions ? ' · project context on' : ''}</>
                ) : (
                  <>All chats · <Link href="/workspaces">choose a project</Link></>
                )}
              </p>
              <h1 className="active-conversation-title">
                {visibleConversation?.title ?? (activeConversationId ? 'Untitled conversation' : 'Select a conversation')}
              </h1>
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
              <div className="message-content space-y-4" role="log" aria-live="polite" aria-relevant="additions" aria-label="Messages">
                {isLoadingMessages ? (
                  <div className="loading-state">Loading messages…</div>
                ) : messageError ? (
                  <div className="state-error">{messageError}</div>
                ) : !activeConversationId ? (
                  <GetStarted />
                ) : activeMessages.length === 0 ? (
                  <div className="message-empty">
                    <div>
                      <p className="message-empty-title">Start the conversation</p>
                      <p className="message-empty-copy">
                        {activeConversationId ? activeProject?.default_agent_id || activeProject?.default_model ? 'Describe a task below. This project\'s default agent and model are used unless you pick others.' : 'Describe a task below. Pick an agent or model if you want to steer the routing; otherwise it is chosen automatically.' : 'Choose a conversation on the left or start a new chat.'}
                      </p>
                    </div>
                  </div>
                ) : (
                  activeMessages.map((m) => (
                    <MessageItemComponent
                      key={m.id}
                      message={m.status === 'pending' && m.role === 'assistant' && streamingReplies[m.id] ? { ...m, content: streamingReplies[m.id].text } : m}
                      getModelDisplayName={getModelDisplayName}
                      getAgentDisplayName={getAgentDisplayName}
                      onSpeak={mediaCaps?.text_to_speech && m.role === 'assistant' && m.status === 'completed' ? (text: string) => void speech.play(text) : undefined}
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
                    aria-label="Scroll to the latest message"
                  >
                    ↓ Latest
                  </button>
                )}
              </div>
            </div>
          </div>

          <form className="composer-panel" aria-label="Message composer" onSubmit={(e) => { e.preventDefault(); void handleSend(); }}>
            <div className="composer-inner">
              <textarea
                ref={composerRef}
                value={draft}
                onKeyDown={onKeyDown}
                onChange={(e) => {
                  setDraft(e.target.value);
                  const el = e.target; el.style.height = 'auto'; el.style.height = `${Math.min(el.scrollHeight, 320)}px`;
                }}
                maxLength={8000}
                rows={2}
                className="field-control composer-textarea"
                placeholder={activeConversationId ? 'Describe the task for the agent…' : 'Start a new chat to send a message'}
                aria-label="Message input"
                aria-describedby="composer-hint"
                disabled={!activeConversationId}
              />
              <div className="composer-toolbar">
                <div className="composer-controls">
                  {agentSelect}
                  {modelSelect}
                  <MediaTools
                    capabilities={mediaCaps}
                    recorderState={recorder.state}
                    voiceMode={voiceMode}
                    speaking={speech.playing}
                    canUpload={Boolean(selectedProjectId)}
                    uploading={uploadingMedia}
                    pending={pendingMedia}
                    error={mediaError ?? recorder.error ?? speech.error}
                    onToggleMic={() => (recorder.state === 'recording' ? recorder.stop() : void recorder.start())}
                    onToggleVoiceMode={toggleVoiceMode}
                    onStopSpeaking={speech.stop}
                    onUpload={(file) => void handleMediaUpload(file)}
                  />
                </div>
                <div className="composer-submit">
                  <span id="composer-hint" className="composer-hint">
                    <span className="composer-hint-keys">Enter to send · Shift+Enter for a new line · </span>
                    <span aria-label={`${draft.length} of 8000 characters`}>{draft.length}/8000</span>
                  </span>
                  {activeExecutionId ? (
                    <button type="button" onClick={() => void handleCancel()} className="button-secondary send-button">Stop</button>
                  ) : null}
                  <button type="submit" disabled={isSending || !draft.trim() || !activeConversationId} className="button-primary send-button">
                    {isSending ? 'Sending…' : 'Send'}
                  </button>
                </div>
              </div>
              <details className="composer-more">
                  <summary>
                    Attachments &amp; media privacy
                    {attachedFileIds.length > 0 ? <span className="nav-badge">{attachedFileIds.length}</span> : null}
                  </summary>
                  <div className="panel-stack">
                    {selectedProjectId && projectFiles.length > 0 ? (
                      <fieldset className="panel-stack composer-files">
                        <legend className="field-label">Attach project files (up to 5)</legend>
                        {projectFiles.map((f) => (
                          <label key={f.id} className="panel-row">
                            <input
                              type="checkbox"
                              checked={attachedFileIds.includes(f.id)}
                              disabled={!attachedFileIds.includes(f.id) && attachedFileIds.length >= 5}
                              onChange={() => setAttachedFileIds((ids) => ids.includes(f.id) ? ids.filter((i) => i !== f.id) : [...ids, f.id].slice(0, 5))}
                            />
                            <span>{f.filename}</span>
                          </label>
                        ))}
                      </fieldset>
                    ) : (
                      <p className="panel-muted">{selectedProjectId ? 'This project has no processed text files yet. Upload them on the Files page.' : 'Select a project in the sidebar to attach its files.'}</p>
                    )}
                    <MediaPrivacy request={requestAuthenticated} />
                  </div>
                </details>
            </div>
          </form>
        </div>
      </div>
    </AppShell>
  );
}