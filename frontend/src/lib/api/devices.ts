import type { AuthenticatedRequest } from '@/lib/api/client';
import type { ClientPlatform } from '@/lib/platform/runtime';

export interface Device {
  id: number;
  device_uid: string;
  name: string;
  platform: string;
  app_version: string | null;
  push_provider: string;
  last_seen_at: string;
  created_at: string;
}

export interface SyncItem { id: number; title: string; at: string }
export type SyncKind = 'conversations' | 'memories' | 'files' | 'workflows' | 'goals' | 'notifications';
export interface SyncTombstone { id: number; at: string }
export interface SyncChanges {
  server_time: string;
  has_more: boolean;
  conversations: SyncItem[];
  memories: SyncItem[];
  files: SyncItem[];
  workflows: SyncItem[];
  goals: SyncItem[];
  notifications: SyncItem[];
  deleted: Record<SyncKind, SyncTombstone[]>;
  /** The cursor is older than the server keeps deletions: reload from the list endpoints. */
  resync_required: boolean;
}

export const registerDevice = (r: AuthenticatedRequest, body: {
  device_uid: string; name: string; platform: ClientPlatform; app_version?: string | null;
  push_provider?: 'none' | 'webpush' | 'fcm' | 'apns'; push_token?: string | null;
}) => r<Device>('/api/v1/devices', { method: 'POST', json: body });
export const listDevices = (r: AuthenticatedRequest) => r<Device[]>('/api/v1/devices');
export const revokeDevice = (r: AuthenticatedRequest, id: number) => r<void>(`/api/v1/devices/${id}`, { method: 'DELETE' });
export const getPushConfig = (r: AuthenticatedRequest) =>
  r<{ enabled: boolean; vapid_public_key: string | null }>('/api/v1/devices/push-config');
export const getSyncChanges = (r: AuthenticatedRequest, since: string | null) =>
  r<SyncChanges>(`/api/v1/sync/changes${since ? `?since=${encodeURIComponent(since)}` : ''}`);
