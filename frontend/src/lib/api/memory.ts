import type { AuthenticatedRequest } from '@/lib/api/platform';
import type {
  Certainty, ConflictItem, Entity, EntityDetail, EntityType, GraphData, GraphPath, IngestSource,
  JobAccepted, MemoryDetail, MemoryItem, MemoryKind, MemoryOverview, MemoryScope, MemorySearchHit,
  MemorySettings, MemoryTier, Relation, RelationDetail,
} from '@/types/memory';

type Req = AuthenticatedRequest;
const get = <T,>(r: Req, path: string) => r<T>(path, { method: 'GET' });
const send = <T,>(r: Req, method: string, path: string, json?: unknown) =>
  r<T>(path, json === undefined ? { method } : { method, json });

const qs = (params: Record<string, string | number | boolean | undefined | null>): string => {
  const out = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') out.set(k, String(v)); });
  const text = out.toString();
  return text ? `?${text}` : '';
};

// --- memories ----------------------------------------------------------------
export interface MemoryFilters {
  scope?: MemoryScope | '';
  tier?: MemoryTier | '';
  kind?: MemoryKind | '';
  certainty?: Certainty | '';
  status?: 'active' | 'archived' | 'superseded' | 'all';
  beforeId?: number | null;
}
export const listMemories = (r: Req, f: MemoryFilters = {}) =>
  get<MemoryItem[]>(r, `/api/v1/memories${qs({
    limit: 50, scope: f.scope, tier: f.tier, kind: f.kind, certainty: f.certainty,
    status: f.status ?? 'active', before_id: f.beforeId,
  })}`);
export interface MemoryInput {
  content: string;
  kind: MemoryKind;
  scope?: MemoryScope;
  project_id?: number | null;
  workspace_id?: number | null;
  agent_id?: string | null;
  tier?: MemoryTier;
  certainty?: Certainty;
}
export const createMemory = (r: Req, input: MemoryInput) => send<MemoryItem>(r, 'POST', '/api/v1/memories', input);
export const searchMemories = (r: Req, query: string, kinds?: MemoryKind[]) =>
  send<MemorySearchHit[]>(r, 'POST', '/api/v1/memories/search', { query, limit: 20, kinds: kinds?.length ? kinds : undefined });
export const getMemory = (r: Req, id: number) => get<MemoryDetail>(r, `/api/v1/memories/${id}`);
export const updateMemory = (r: Req, id: number, patch: Partial<Pick<MemoryInput, 'content' | 'kind' | 'tier' | 'certainty'>> & { clear_expiry?: boolean }) =>
  send<MemoryItem>(r, 'PATCH', `/api/v1/memories/${id}`, patch);
export const confirmMemory = (r: Req, id: number) => send<MemoryItem>(r, 'POST', `/api/v1/memories/${id}/confirm`);
export const archiveMemory = (r: Req, id: number) => send<MemoryItem>(r, 'POST', `/api/v1/memories/${id}/archive`);
export const restoreMemory = (r: Req, id: number) => send<MemoryItem>(r, 'POST', `/api/v1/memories/${id}/restore`);
export const restoreMemoryVersion = (r: Req, id: number, version: number) =>
  send<MemoryItem>(r, 'POST', `/api/v1/memories/${id}/versions/${version}/restore`);
export const changeMemoryScope = (r: Req, id: number, scope: MemoryScope, projectId?: number | null) =>
  send<MemoryItem>(r, 'PUT', `/api/v1/memories/${id}/scope`, { scope, project_id: projectId ?? null });
export const deleteMemory = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/memories/${id}`);
export const deleteAllMemories = (r: Req, includeGraph = true) =>
  send<void>(r, 'DELETE', `/api/v1/memories${qs({ confirm: true, include_graph: includeGraph })}`);
export const getOverview = (r: Req) => get<MemoryOverview>(r, '/api/v1/memories/overview');
export const listStale = (r: Req) => get<MemoryItem[]>(r, '/api/v1/memories/stale');
export const listConflicts = (r: Req) => get<ConflictItem[]>(r, '/api/v1/memories/conflicts');
export const resolveConflict = (r: Req, id: number, resolution: 'keep_first' | 'keep_second' | 'keep_both' | 'dismiss') =>
  send<ConflictItem>(r, 'POST', `/api/v1/memories/conflicts/${id}/resolve`, { resolution });
export const getSettings = (r: Req) => get<MemorySettings>(r, '/api/v1/memories/settings');
export const updateSettings = (r: Req, patch: Partial<Pick<MemorySettings, 'enabled' | 'auto_extract'>> & {
  short_term_ttl_hours?: number; episodic_retention_days?: number;
  clear_short_term_ttl?: boolean; clear_episodic_retention?: boolean;
}) => send<MemorySettings>(r, 'PUT', '/api/v1/memories/settings', patch);
export const ingest = (r: Req, sourceType: IngestSource, sourceId: number) =>
  send<JobAccepted>(r, 'POST', '/api/v1/memories/ingest', { source_type: sourceType, source_id: sourceId });
export const consolidate = (r: Req) => send<JobAccepted>(r, 'POST', '/api/v1/memories/consolidate');
export const exportMemories = (r: Req) => get<Record<string, unknown>>(r, '/api/v1/memories/export');

// --- knowledge graph ------------------------------------------------------------
export const listEntities = (r: Req, query = '', type: EntityType | '' = '') =>
  get<Entity[]>(r, `/api/v1/knowledge/entities${qs({ q: query, type, limit: 100 })}`);
export const createEntity = (r: Req, name: string, type: EntityType, description: string) =>
  send<Entity>(r, 'POST', '/api/v1/knowledge/entities', { name, type, description });
export const getEntity = (r: Req, id: number) => get<EntityDetail>(r, `/api/v1/knowledge/entities/${id}`);
export const updateEntity = (r: Req, id: number, patch: Partial<Pick<Entity, 'name' | 'type' | 'description' | 'status' | 'certainty'>>) =>
  send<Entity>(r, 'PATCH', `/api/v1/knowledge/entities/${id}`, patch);
export const deleteEntity = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/knowledge/entities/${id}`);
export const createRelation = (r: Req, sourceId: number, targetId: number, relationType: string) =>
  send<Relation>(r, 'POST', '/api/v1/knowledge/relations', {
    source_entity_id: sourceId, target_entity_id: targetId, relation_type: relationType,
  });
export const getRelation = (r: Req, id: number) => get<RelationDetail>(r, `/api/v1/knowledge/relations/${id}`);
export const archiveRelation = (r: Req, id: number, status: 'active' | 'archived') =>
  send<Relation>(r, 'PATCH', `/api/v1/knowledge/relations/${id}`, { status });
export const deleteRelation = (r: Req, id: number) => send<void>(r, 'DELETE', `/api/v1/knowledge/relations/${id}`);
export const getGraph = (r: Req, centerId?: number | null, depth = 1) =>
  get<GraphData>(r, `/api/v1/knowledge/graph${qs({ center_id: centerId, depth, limit: 100 })}`);
export const findPath = (r: Req, fromId: number, toId: number) =>
  get<GraphPath>(r, `/api/v1/knowledge/path${qs({ from_id: fromId, to_id: toId, max_depth: 3 })}`);
