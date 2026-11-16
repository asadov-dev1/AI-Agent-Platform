export type MemoryKind = 'fact' | 'preference' | 'note' | 'summary' | 'decision' | 'episode';
export type MemoryScope = 'user' | 'project' | 'workspace' | 'agent';
export type MemoryTier = 'short_term' | 'long_term' | 'episodic' | 'semantic';
export type MemoryStatus = 'active' | 'superseded' | 'archived';
export type Certainty = 'stated' | 'inferred' | 'uncertain';

export interface MemoryItem {
  id: number;
  project_id: number | null;
  workspace_id: number | null;
  agent_id: string | null;
  scope: MemoryScope;
  tier: MemoryTier;
  status: MemoryStatus;
  certainty: Certainty;
  confidence: number;
  version: number;
  superseded_by_id: number | null;
  expires_at: string | null;
  kind: MemoryKind;
  source: 'user' | 'agent';
  content: string;
  has_embedding: boolean;
  created_at: string;
  updated_at: string | null;
  last_accessed_at: string | null;
}

export interface MemorySearchHit {
  memory: MemoryItem;
  match: 'semantic' | 'text' | 'graph';
  score: number;
  relevance: number;
  freshness: number;
  confidence: number;
  matched_by: string[];
  graph_hops: number | null;
}

export interface SourceItem {
  source_type: string;
  source_id: number | null;
  source_ref: string | null;
  excerpt: string | null;
  created_at: string;
}

export interface MemoryVersion {
  version: number;
  content: string;
  kind: MemoryKind;
  certainty: Certainty;
  confidence: number;
  change_reason: string;
  changed_by: string;
  created_at: string;
}

export interface LinkedEntity { id: number; name: string; type: string }

export interface ConflictItem {
  id: number;
  reason: string;
  status: 'open' | 'resolved' | 'dismissed';
  detected_at: string;
  resolved_at: string | null;
  first: MemoryItem | null;
  second: MemoryItem | null;
}

export interface MemoryDetail {
  memory: MemoryItem;
  sources: SourceItem[];
  versions: MemoryVersion[];
  entities: LinkedEntity[];
  open_conflicts: ConflictItem[];
}

export interface MemorySettings {
  enabled: boolean;
  auto_extract: boolean;
  short_term_ttl_hours: number | null;
  episodic_retention_days: number | null;
  effective_short_term_ttl_hours: number;
}

export interface MemoryOverview {
  memories: number;
  by_status: Record<string, number>;
  open_conflicts: number;
  entities: number;
  relations: number;
}

export type EntityType =
  | 'person' | 'organization' | 'project' | 'concept' | 'document' | 'decision'
  | 'repository' | 'technology' | 'event' | 'other';

export interface Entity {
  id: number;
  project_id: number | null;
  type: EntityType;
  name: string;
  description: string;
  status: 'active' | 'archived';
  certainty: Certainty;
  confidence: number;
  created_at: string;
  updated_at: string;
}

export interface Relation {
  id: number;
  source_entity_id: number;
  target_entity_id: number;
  relation_type: string;
  status: 'active' | 'archived';
  certainty: Certainty;
  confidence: number;
}

export interface GraphNode extends Entity { hops: number }
export interface GraphData { nodes: GraphNode[]; edges: Relation[]; truncated: boolean }
export interface GraphPath { found: boolean; nodes: Entity[]; edges: Relation[] }

export interface EntityDetail {
  entity: Entity;
  sources: SourceItem[];
  relations: Relation[];
  neighbours: Entity[];
  memories: MemoryItem[];
}

export interface RelationDetail { relation: Relation; sources: SourceItem[] }
export interface JobAccepted { job_id: number; status: string }
export type IngestSource = 'goal_run' | 'research' | 'conversation' | 'file' | 'code_project';
