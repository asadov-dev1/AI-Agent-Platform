import { ApiClientError, buildApiUrl } from '@/lib/api/client';

type Req = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

export interface MediaCapabilities {
  speech_to_text: boolean;
  text_to_speech: boolean;
  vision: boolean;
  max_image_bytes: number;
  max_media_bytes: number;
  max_voice_clip_bytes: number;
  max_voice_clip_seconds: number;
  max_audio_seconds: number;
  max_video_seconds: number;
  max_tts_chars: number;
  daily_file_limit: number;
}

export interface MediaPreferences {
  allow_external_processing: boolean;
  delete_source_after_processing: boolean;
  tts_voice: string | null;
}

export interface MediaAsset {
  file_id: number;
  kind: 'image' | 'audio' | 'video';
  status: 'pending' | 'processing' | 'ready' | 'failed' | 'skipped';
  duration_seconds: number | null;
  language: string | null;
  transcript: string | null;
  segments: { start: number; end: number; text: string }[];
  frames: { t: number; description: string }[];
  summary: string | null;
  source_deleted: boolean;
  error: string | null;
}

export const getMediaCapabilities = (r: Req) => r<MediaCapabilities>('/api/v1/media/capabilities');
export const getMediaPreferences = (r: Req) => r<MediaPreferences>('/api/v1/media/preferences');
export const saveMediaPreferences = (r: Req, json: MediaPreferences) =>
  r<MediaPreferences>('/api/v1/media/preferences', { method: 'PUT', json });
export const getMediaAsset = (r: Req, fileId: number) => r<MediaAsset>(`/api/v1/media/files/${fileId}`);
export const askAboutMedia = (r: Req, fileId: number, question: string, timestampSeconds?: number) =>
  r<{ answer: string }>(`/api/v1/media/files/${fileId}/ask`, {
    method: 'POST',
    json: { question, timestamp_seconds: timestampSeconds ?? null },
  });

export function transcribeClip(r: Req, clip: Blob): Promise<{ text: string; language: string | null; duration_seconds: number }> {
  const body = new FormData();
  body.append('audio', clip, 'recording');
  return r('/api/v1/media/transcribe', { method: 'POST', body });
}

/** Synthesised speech as an audio Blob. The response is binary, so it
 *  bypasses the JSON request helper. */
export async function synthesizeSpeech(accessToken: string | null, text: string, signal?: AbortSignal): Promise<Blob> {
  const response = await fetch(buildApiUrl('/api/v1/media/speak'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}) },
    body: JSON.stringify({ text }),
    cache: 'no-store',
    signal,
  });
  if (!response.ok) {
    let message = 'Could not generate speech.';
    try {
      const payload = (await response.json()) as { message?: string; detail?: string };
      message = payload.message ?? payload.detail ?? message;
    } catch { /* non-JSON error body */ }
    throw new ApiClientError(response.status, message);
  }
  return response.blob();
}
