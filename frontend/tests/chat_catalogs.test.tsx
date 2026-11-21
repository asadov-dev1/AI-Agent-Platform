import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const auth = vi.hoisted(() => ({ isAuthenticated: true, requestAuthenticated: vi.fn() }));
vi.mock('@/components/providers/auth-provider', () => ({ useAuth: () => auth }));
const catalog = vi.hoisted(() => ({ getModels: vi.fn(), getAgents: vi.fn() }));
vi.mock('@/lib/api/catalog', () => catalog);

import { useChatCatalogs } from '@/lib/use-chat-catalogs';

describe('useChatCatalogs (model-selector flicker regression)', () => {
  beforeEach(() => {
    auth.isAuthenticated = true;
    auth.requestAuthenticated = vi.fn();
    catalog.getModels.mockReset().mockResolvedValue([{ model_id: 'm1', display_name: 'Model 1' }]);
    catalog.getAgents.mockReset().mockResolvedValue([{ agent_id: 'general', display_name: 'General' }]);
  });

  it('starts in the loading state, so the first paint is not an empty "Auto model" list', async () => {
    const { result } = renderHook(() => useChatCatalogs());
    expect(result.current.isLoading).toBe(true);
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.models.map(m => m.model_id)).toEqual(['m1']);
    expect(result.current.agents.map(a => a.agent_id)).toEqual(['general']);
  });

  it('does not refetch or return to loading when the access token refreshes', async () => {
    const { result, rerender } = renderHook(() => useChatCatalogs());
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    for (let i = 0; i < 3; i++) {
      auth.requestAuthenticated = vi.fn(); // new identity, as after each token refresh
      rerender();
      expect(result.current.isLoading).toBe(false);
    }
    await act(async () => {});
    expect(catalog.getModels).toHaveBeenCalledTimes(1);
    expect(result.current.models).toHaveLength(1);
  });

  it('settles out of loading when the catalog request fails', async () => {
    catalog.getModels.mockRejectedValue(new Error('offline'));
    const { result } = renderHook(() => useChatCatalogs());
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.models).toEqual([]);
  });
});
