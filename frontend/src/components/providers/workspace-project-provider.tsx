'use client';

import { createContext, useCallback, useContext, useMemo, useSyncExternalStore, type ReactNode, type ReactElement } from 'react';

interface WorkspaceProjectContextValue {
  selectedWorkspaceId: number | null;
  selectedProjectId: number | null;
  setSelectedWorkspaceId: (id: number | null) => void;
  setSelectedProjectId: (id: number | null) => void;
}

const WorkspaceProjectContext = createContext<WorkspaceProjectContextValue | null>(null);

// Every page mounts its own PageFrame, so without persistence the selection
// was lost on each navigation. The ids are not secrets (the server checks
// membership on every request); sessionStorage keeps them per tab only.
const STORAGE_KEY = 'aap.selection.v1';
const CHANGE_EVENT = 'aap:selection-change';

interface Selection { w: number | null; p: number | null }

function readRaw(): string | null {
  try { return window.sessionStorage.getItem(STORAGE_KEY); } catch { return null; }
}

export function parseSelection(raw: string | null): Selection {
  if (!raw) return { w: null, p: null };
  try {
    const parsed = JSON.parse(raw) as { w?: unknown; p?: unknown };
    const num = (v: unknown) => (typeof v === 'number' && Number.isInteger(v) && v > 0 ? v : null);
    return { w: num(parsed.w), p: num(parsed.p) };
  } catch {
    return { w: null, p: null };
  }
}

function write(next: Selection): void {
  try { window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next)); } catch { /* storage unavailable */ }
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener(CHANGE_EVENT, onChange);
  return () => window.removeEventListener(CHANGE_EVENT, onChange);
}

export function clearStoredSelection(): void {
  try { window.sessionStorage.removeItem(STORAGE_KEY); } catch { /* storage unavailable */ }
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

export function WorkspaceProjectProvider({ children }: { children: ReactNode }): ReactElement {
  // The server snapshot is null, so the first client frame matches the
  // server render (no hydration mismatch); the stored value applies after.
  const raw = useSyncExternalStore(subscribe, readRaw, () => null);
  const { w: selectedWorkspaceId, p: selectedProjectId } = useMemo(() => parseSelection(raw), [raw]);

  const setSelectedWorkspaceId = useCallback((id: number | null) => {
    write({ w: id, p: parseSelection(readRaw()).p });
  }, []);
  const setSelectedProjectId = useCallback((id: number | null) => {
    write({ w: parseSelection(readRaw()).w, p: id });
  }, []);

  const value = useMemo(
    () => ({ selectedWorkspaceId, selectedProjectId, setSelectedWorkspaceId, setSelectedProjectId }),
    [selectedWorkspaceId, selectedProjectId, setSelectedWorkspaceId, setSelectedProjectId],
  );
  return <WorkspaceProjectContext.Provider value={value}>{children}</WorkspaceProjectContext.Provider>;
}

export function useWorkspaceProject(): WorkspaceProjectContextValue {
  const context = useContext(WorkspaceProjectContext);
  if (!context) {
    throw new Error('useWorkspaceProject must be used within a WorkspaceProjectProvider');
  }
  return context;
}
