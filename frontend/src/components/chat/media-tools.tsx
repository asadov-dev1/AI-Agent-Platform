'use client';

import { useEffect, useRef, useState, type ReactElement } from 'react';

import { getMediaPreferences, saveMediaPreferences, type MediaCapabilities, type MediaPreferences } from '@/lib/api/media';
import type { RecorderState } from '@/components/chat/use-voice';
import type { FileItem } from '@/types/platform';

type Req = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

interface MediaToolsProps {
  capabilities: MediaCapabilities | null;
  recorderState: RecorderState;
  voiceMode: boolean;
  speaking: boolean;
  canUpload: boolean;
  uploading: boolean;
  pending: FileItem[];
  error: string | null;
  onToggleMic: () => void;
  onToggleVoiceMode: () => void;
  onStopSpeaking: () => void;
  onUpload: (file: File) => void;
}

/** Voice + media controls for the composer: dictation, real-time voice
 *  mode, and image / audio / video upload. Controls the server cannot
 *  honour (provider not configured) are disabled with the reason shown. */
export function MediaTools(props: MediaToolsProps): ReactElement {
  const { capabilities: caps, recorderState, voiceMode, speaking } = props;
  const input = useRef<HTMLInputElement>(null);
  const micAvailable = caps?.speech_to_text ?? false;
  const voiceModeAvailable = micAvailable && (caps?.text_to_speech ?? false);
  const accept = [caps?.vision ? 'image/png,image/jpeg,image/webp,image/gif' : '', caps?.speech_to_text ? 'audio/*,video/*' : 'video/*']
    .filter(Boolean).join(',');
  const micLabel = recorderState === 'recording' ? 'Stop recording' : recorderState === 'transcribing' ? 'Transcribing…' : 'Dictate';

  return (
    <div className="panel-stack" role="group" aria-label="Voice and media">
      <div className="panel-row">
        <button type="button" className="button-secondary" onClick={props.onToggleMic}
          disabled={!micAvailable || recorderState === 'transcribing' || voiceMode}
          aria-pressed={recorderState === 'recording'} title={micAvailable ? undefined : 'Speech-to-text is not configured on this server'}>
          {recorderState === 'recording' ? '● ' : '🎤 '}{micLabel}
        </button>
        <button type="button" className="button-secondary" onClick={props.onToggleVoiceMode}
          disabled={!voiceModeAvailable} aria-pressed={voiceMode}
          title={voiceModeAvailable ? undefined : 'Voice mode needs speech-to-text and text-to-speech'}>
          {voiceMode ? 'End voice mode' : 'Voice mode'}
        </button>
        {speaking && <button type="button" className="button-secondary" onClick={props.onStopSpeaking}>Stop speaking</button>}
        <input ref={input} type="file" accept={accept} className="visually-hidden" aria-label="Upload image, audio or video"
          onChange={(e) => { const f = e.target.files?.[0]; if (f) props.onUpload(f); e.target.value = ''; }} />
        <button type="button" className="button-secondary" disabled={!props.canUpload || props.uploading || !accept}
          onClick={() => input.current?.click()}
          title={props.canUpload ? undefined : 'Select a project to upload media'}>
          {props.uploading ? 'Uploading…' : 'Add image / audio / video'}
        </button>
      </div>
      {voiceMode && (
        <p className="panel-muted" role="status">
          {recorderState === 'recording' ? 'Listening… pause to send.' : recorderState === 'transcribing' ? 'Transcribing…' : speaking ? 'Speaking…' : 'Waiting for the reply…'}
        </p>
      )}
      {props.pending.map((f) => (
        <p key={f.id} className="panel-muted" role="status">
          {f.filename}: {f.status === 'failed' ? `failed — ${f.error ?? 'could not be processed'}` : 'analysing…'}
        </p>
      ))}
      {props.error && <div className="state-error" role="alert">{props.error}</div>}
    </div>
  );
}

/** Privacy controls: whether media may be sent to external AI providers
 *  and whether originals are deleted after analysis. */
export function MediaPrivacy({ request }: { request: Req }): ReactElement {
  const [prefs, setPrefs] = useState<MediaPreferences | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void getMediaPreferences(request).then((p) => { if (!cancelled) setPrefs(p); }).catch(() => { if (!cancelled) setError('Could not load privacy settings.'); });
    return () => { cancelled = true; };
  }, [request]);

  const update = async (change: Partial<MediaPreferences>) => {
    if (!prefs) return;
    const next = { ...prefs, ...change };
    setPrefs(next);
    try { setPrefs(await saveMediaPreferences(request, next)); setError(null); }
    catch { setPrefs(prefs); setError('Could not save privacy settings.'); }
  };

  return (
    <details>
      <summary className="field-label">Media privacy</summary>
      {prefs && (
        <div className="panel-stack">
          <label className="panel-row">
            <input type="checkbox" checked={prefs.allow_external_processing}
              onChange={(e) => void update({ allow_external_processing: e.target.checked })} />
            <span>Allow audio, images and video to be sent to AI providers for transcription and analysis</span>
          </label>
          <label className="panel-row">
            <input type="checkbox" checked={prefs.delete_source_after_processing}
              onChange={(e) => void update({ delete_source_after_processing: e.target.checked })} />
            <span>Delete the original media file after it is analysed (keep only the text)</span>
          </label>
        </div>
      )}
      {error && <div className="state-error" role="alert">{error}</div>}
    </details>
  );
}
