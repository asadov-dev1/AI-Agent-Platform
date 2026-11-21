'use client';

import { useEffect, useRef, useState } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { getAgents, getModels } from '@/lib/api/catalog';
import type { AgentCatalogEntry, ModelCatalogEntry } from '@/types/api';

export interface ChatCatalogs {
  models: ModelCatalogEntry[];
  agents: AgentCatalogEntry[];
  /** True only until the first load for the signed-in session settles. */
  isLoading: boolean;
}

/**
 * Model and agent catalogs for the chat composer.
 *
 * Loaded once per authenticated session. ``requestAuthenticated`` changes
 * identity on every access-token refresh, so it is read through a ref:
 * depending on it directly re-fetched the catalogs on each refresh and
 * flashed the selectors to a disabled "Loading…" state (the model-selector
 * flicker). ``isLoading`` starts true so the first paint does not show an
 * empty "Auto model" list that is then replaced by "Loading…".
 */
export function useChatCatalogs(): ChatCatalogs {
  const { isAuthenticated, requestAuthenticated } = useAuth();
  const requestRef = useRef(requestAuthenticated);
  useEffect(() => { requestRef.current = requestAuthenticated; }, [requestAuthenticated]);

  const [models, setModels] = useState<ModelCatalogEntry[]>([]);
  const [agents, setAgents] = useState<AgentCatalogEntry[]>([]);
  const [isLoading, setIsLoading] = useState(true);

  useEffect(() => {
    if (!isAuthenticated) return;
    let active = true;
    const request = requestRef.current;
    Promise.all([getModels(request), getAgents(request)])
      .then(([m, a]) => { if (active) { setModels(m); setAgents(a); } })
      .catch(() => { /* selectors fall back to Auto / Any; sending still works */ })
      .finally(() => { if (active) setIsLoading(false); });
    return () => { active = false; };
  }, [isAuthenticated]);

  return { models, agents, isLoading };
}
