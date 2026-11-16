import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; init?: { method?: string; json?: unknown } }> = [];
const memory = (over: Record<string, unknown> = {}) => ({
  id: 5, project_id: null, workspace_id: null, agent_id: null, scope: 'user', tier: 'long_term', status: 'active',
  certainty: 'uncertain', confidence: 0.5, version: 1, superseded_by_id: null, expires_at: null, kind: 'note',
  source: 'agent', content: 'Atlas may need sharding', has_embedding: true, created_at: '2026-11-16T00:00:00Z',
  updated_at: '2026-11-16T00:00:00Z', last_accessed_at: null, ...over,
});
const entity = (id: number, name: string, type = 'project', over: Record<string, unknown> = {}) => ({
  id, project_id: null, type, name, description: `${name} description`, status: 'active', certainty: 'inferred',
  confidence: 0.7, created_at: '2026-11-16T00:00:00Z', updated_at: '2026-11-16T00:00:00Z', ...over,
});
let settings = { enabled: true, auto_extract: true, short_term_ttl_hours: null, episodic_retention_days: null, effective_short_term_ttl_hours: 72 };

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: { method?: string; json?: unknown }) => {
      calls.push({ path, init });
      const method = init?.method ?? 'GET';
      if (path.startsWith('/api/v1/memories/overview')) {
        return { memories: 1, by_status: { active: 1 }, open_conflicts: 2, entities: 2, relations: 1 };
      }
      if (path === '/api/v1/memories/5') {
        return {
          memory: memory(), sources: [{ source_type: 'goal_run', source_id: 9, source_ref: 'Goal run #9', excerpt: 'we might shard', created_at: '2026-11-16T00:00:00Z' }],
          versions: [], entities: [{ id: 1, name: 'Atlas', type: 'project' }], open_conflicts: [],
        };
      }
      if (path === '/api/v1/memories/5/confirm') return memory({ certainty: 'stated', confidence: 1 });
      if (path.startsWith('/api/v1/memories?')) return [memory()];
      if (path.startsWith('/api/v1/memories/settings')) {
        if (method === 'PUT') settings = { ...settings, ...(init?.json as object) };
        return settings;
      }
      if (path.startsWith('/api/v1/projects')) return [];
      if (path.startsWith('/api/v1/knowledge/graph')) {
        return {
          nodes: [{ ...entity(1, 'Atlas'), hops: 0 }, { ...entity(2, 'PostgreSQL', 'technology', { certainty: 'stated' }), hops: 1 }],
          edges: [{ id: 10, source_entity_id: 1, target_entity_id: 2, relation_type: 'depends_on', status: 'active', certainty: 'inferred', confidence: 0.7 }],
          truncated: false,
        };
      }
      if (path === '/api/v1/knowledge/entities/1') {
        return {
          entity: entity(1, 'Atlas'), sources: [{ source_type: 'research', source_id: 3, source_ref: 'https://a.example/p', excerpt: 'Atlas uses Postgres', created_at: '2026-11-16T00:00:00Z' }],
          relations: [{ id: 10, source_entity_id: 1, target_entity_id: 2, relation_type: 'depends_on', status: 'active', certainty: 'inferred', confidence: 0.7 }],
          neighbours: [entity(2, 'PostgreSQL', 'technology')], memories: [memory({ id: 6, content: 'Atlas stores data in Postgres' })],
        };
      }
      return [];
    },
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));

import { MemoryPanel } from '@/components/platform/memory-panel';
import * as api from '@/lib/api/memory';
import { layoutGraph } from '@/lib/graph-layout';

beforeEach(() => { calls.length = 0; settings = { ...settings, enabled: true, auto_extract: true }; });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('graph layout', () => {
  const nodes = [1, 2, 3, 4].map((id) => ({ id }));
  const edges = [{ source: 1, target: 2 }, { source: 2, target: 3 }, { source: 3, target: 4 }];

  it('is deterministic and keeps every node inside the canvas', () => {
    const a = layoutGraph(nodes, edges, 800, 520);
    const b = layoutGraph(nodes, edges, 800, 520);
    expect([...a.entries()]).toEqual([...b.entries()]);
    for (const p of a.values()) {
      expect(p.x).toBeGreaterThanOrEqual(30); expect(p.x).toBeLessThanOrEqual(770);
      expect(p.y).toBeGreaterThanOrEqual(30); expect(p.y).toBeLessThanOrEqual(490);
    }
  });

  it('separates nodes, pulls linked nodes closer than unlinked ones, and ignores dangling edges', () => {
    const pos = layoutGraph(nodes, [...edges, { source: 1, target: 99 }]);
    const d = (x: number, y: number) => Math.hypot(pos.get(x)!.x - pos.get(y)!.x, pos.get(x)!.y - pos.get(y)!.y);
    expect(d(1, 3)).toBeGreaterThan(20);
    expect(d(1, 2)).toBeLessThan(d(1, 4));
    expect(layoutGraph([], []).size).toBe(0);
    expect(layoutGraph([{ id: 7 }], []).get(7)).toEqual({ x: 400, y: 260 });
  });
});

describe('memory API client', () => {
  const recorder = () => {
    const seen: Array<{ path: string; init?: { method?: string; json?: unknown } }> = [];
    const request = (async (path: string, init?: { method?: string; json?: unknown }) => { seen.push({ path, init }); return undefined; }) as unknown as Parameters<typeof api.getOverview>[0];
    return { request, seen };
  };

  it('builds filtered list, delete-all and graph URLs', async () => {
    const { request, seen } = recorder();
    await api.listMemories(request, { scope: 'project', certainty: 'uncertain', status: 'archived', beforeId: 12 });
    await api.deleteAllMemories(request, false);
    await api.getGraph(request, 4, 2);
    await api.findPath(request, 1, 2);
    expect(seen[0].path).toBe('/api/v1/memories?limit=50&scope=project&certainty=uncertain&status=archived&before_id=12');
    expect(seen[1].path).toBe('/api/v1/memories?confirm=true&include_graph=false');
    expect(seen[1].init?.method).toBe('DELETE');
    expect(seen[2].path).toBe('/api/v1/knowledge/graph?center_id=4&depth=2&limit=100');
    expect(seen[3].path).toBe('/api/v1/knowledge/path?from_id=1&to_id=2&max_depth=3');
  });

  it('encodes user text in entity search and sends mutations as JSON', async () => {
    const { request, seen } = recorder();
    await api.listEntities(request, 'a&b=c d', 'person');
    await api.resolveConflict(request, 3, 'keep_second');
    await api.createRelation(request, 1, 2, 'depends_on');
    expect(seen[0].path).toBe('/api/v1/knowledge/entities?q=a%26b%3Dc+d&type=person&limit=100');
    expect(seen[1].init).toEqual({ method: 'POST', json: { resolution: 'keep_second' } });
    expect(seen[2].init?.json).toEqual({ source_entity_id: 1, target_entity_id: 2, relation_type: 'depends_on' });
  });
});

describe('Memory & Knowledge page', () => {
  it('shows the library, flags unconfirmed memories and confirms only on the user\'s action', async () => {
    render(<MemoryPanel />);
    expect(await screen.findByRole('heading', { name: 'Memory & Knowledge' })).toBeTruthy();
    expect(await screen.findByText(/2 to review/)).toBeTruthy();
    expect(await screen.findByText('uncertain')).toBeTruthy();

    fireEvent.click(await screen.findByRole('button', { name: /Inspect memory: Atlas may need sharding/ }));
    expect(await screen.findByText('Goal run #9')).toBeTruthy();
    // Internal sources have no page to open: shown as plain text, never as a dead link.
    expect(screen.queryByRole('link', { name: 'Goal run #9' })).toBeNull();
    // An unconfirmed memory cannot be relabelled a fact.
    const factOption = within(screen.getByLabelText('Kind', { selector: '#inspector-kind' })).getByRole('option', { name: /fact/ }) as HTMLOptionElement;
    expect(factOption.disabled).toBe(true);
    expect(calls.some((c) => c.path.endsWith('/confirm'))).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Confirm as true' }));
    await waitFor(() => expect(calls.some((c) => c.path === '/api/v1/memories/5/confirm' && c.init?.method === 'POST')).toBe(true));
  });

  it('renders an accessible graph, inspects an entity\'s sources and relationships', async () => {
    render(<MemoryPanel />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Knowledge graph' }));
    const atlas = await screen.findByRole('button', { name: 'Atlas, project, inferred' });
    expect(screen.getByRole('button', { name: 'PostgreSQL, technology' })).toBeTruthy();
    fireEvent.click(atlas);
    expect(await screen.findByText('https://a.example/p')).toBeTruthy();
    expect(await screen.findByText('Atlas → depends_on → PostgreSQL')).toBeTruthy();
    expect(screen.getByText('Atlas stores data in Postgres')).toBeTruthy();
    const link = screen.getByRole('link', { name: 'https://a.example/p' });
    expect(link.getAttribute('href')).toBe('https://a.example/p');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
  });

  it('privacy switches call the settings API and export is available', async () => {
    render(<MemoryPanel />);
    fireEvent.click(await screen.findByRole('tab', { name: /Privacy/ }));
    const toggle = await screen.findByRole('checkbox', { name: /Use memory/ });
    fireEvent.click(toggle);
    await waitFor(() => expect(calls.some((c) => c.path === '/api/v1/memories/settings' && c.init?.method === 'PUT' && JSON.stringify(c.init.json) === '{"enabled":false}')).toBe(true));
    expect(screen.getByRole('button', { name: /Export everything/ })).toBeTruthy();
  });
});
