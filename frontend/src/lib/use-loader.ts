'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { SYNC_EVENT } from '@/lib/platform/runtime';

import { useAuth } from '@/components/providers/auth-provider';

export const SIGNED_OUT_MESSAGE = 'Your session has ended. Sign in again to continue.';

export interface LoaderState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  reload: () => Promise<void>;
}

/**
 * Loads data once the session is authenticated, exposes loading/error
 * state and a reload function. Optional polling keeps live views (job
 * runs, approvals) fresh; polling stops when the tab is hidden.
 */
export function useLoader<T>(
  load: (request: ReturnType<typeof useAuth>['requestAuthenticated']) => Promise<T>,
  deps: ReadonlyArray<unknown> = [],
  pollMs?: number,
): LoaderState<T> {
  const { isAuthenticated, requestAuthenticated, status } = useAuth();
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const loadRef = useRef(load);
  useEffect(() => { loadRef.current = load; });

  const run = useCallback(
    async () => {
      if (!isAuthenticated) return;
      try {
        setData(await loadRef.current(requestAuthenticated));
        setError(null);
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : 'The request failed.');
      } finally {
        setLoading(false);
      }
    },
    [isAuthenticated, requestAuthenticated],
  );

  // Fetches on mount and whenever the dependencies change. Refetches keep
  // showing the previous data (no loading flash); `reload()` is the explicit
  // user-driven refresh and does show the loading state.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void run(); }, [run, ...deps]);

  useEffect(() => {
    if (!pollMs) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void run();
    }, pollMs);
    return () => window.clearInterval(timer);
  }, [pollMs, run]);

  // Another device changed something: refetch quietly.
  useEffect(() => {
    const onSync = () => { void run(); };
    window.addEventListener(SYNC_EVENT, onSync);
    return () => window.removeEventListener(SYNC_EVENT, onSync);
  }, [run]);

  const reload = useCallback(async () => { setLoading(true); await run(); }, [run]);
  // The session ended (expired, revoked, signed out elsewhere): say so
  // instead of showing "Loading…" forever, and show nothing loaded for it.
  if (status === 'unauthenticated') return { data: null, loading: false, error: SIGNED_OUT_MESSAGE, reload };
  return { data, loading, error, reload };
}

/** Runs a mutation, reporting failures through `onError`. */
export function useAction(onError: (message: string) => void) {
  const [busy, setBusy] = useState(false);
  const act = useCallback(
    async (fn: () => Promise<unknown>): Promise<boolean> => {
      setBusy(true);
      try {
        await fn();
        return true;
      } catch (caught) {
        onError(caught instanceof Error ? caught.message : 'The action failed.');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [onError],
  );
  return { busy, act };
}
