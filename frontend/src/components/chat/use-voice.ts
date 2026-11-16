'use client';

import { useCallback, useEffect, useRef, useState } from 'react';

export type RecorderState = 'idle' | 'recording' | 'transcribing';

interface RecorderOptions {
  /** Turns a finished recording into text (server-side speech-to-text). */
  transcribe: (clip: Blob) => Promise<string>;
  onText: (text: string) => void;
  maxSeconds: number;
  /** Stop on its own after this long a pause once speech was heard (voice mode). */
  autoStopSilenceMs?: number;
}

const SPEECH_RMS = 0.02;

/** Records the microphone with MediaRecorder; optional silence detection
 *  via an AnalyserNode so voice mode needs no push-to-talk. */
export function useVoiceRecorder({ transcribe, onText, maxSeconds, autoStopSilenceMs }: RecorderOptions) {
  const [state, setState] = useState<RecorderState>('idle');
  const [error, setError] = useState<string | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const cleanup = useRef<(() => void) | null>(null);
  const cancelled = useRef(false);
  const latest = useRef({ transcribe, onText });
  useEffect(() => { latest.current = { transcribe, onText }; });

  const stop = useCallback(() => {
    if (recorder.current && recorder.current.state !== 'inactive') recorder.current.stop();
  }, []);

  const cancel = useCallback(() => {
    cancelled.current = true;
    stop();
  }, [stop]);

  const start = useCallback(async () => {
    if (recorder.current && recorder.current.state !== 'inactive') return;
    setError(null);
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setError('This browser does not support audio recording.');
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setError('Microphone access was denied.');
      return;
    }
    cancelled.current = false;
    const chunks: BlobPart[] = [];
    const media = new MediaRecorder(stream);
    recorder.current = media;

    let timer: ReturnType<typeof setInterval> | undefined;
    let audioContext: AudioContext | undefined;
    if (autoStopSilenceMs) {
      audioContext = new AudioContext();
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 1024;
      audioContext.createMediaStreamSource(stream).connect(analyser);
      const samples = new Float32Array(analyser.fftSize);
      let heardSpeech = false;
      let lastVoice = Date.now();
      timer = setInterval(() => {
        analyser.getFloatTimeDomainData(samples);
        const rms = Math.sqrt(samples.reduce((sum, v) => sum + v * v, 0) / samples.length);
        if (rms > SPEECH_RMS) { heardSpeech = true; lastVoice = Date.now(); }
        else if (heardSpeech && Date.now() - lastVoice > autoStopSilenceMs) stop();
      }, 100);
    }
    const limit = setTimeout(stop, maxSeconds * 1000);
    cleanup.current = () => {
      clearTimeout(limit);
      if (timer) clearInterval(timer);
      void audioContext?.close();
      stream.getTracks().forEach((track) => track.stop());
    };

    media.ondataavailable = (event) => { if (event.data.size > 0) chunks.push(event.data); };
    media.onstop = () => {
      cleanup.current?.();
      cleanup.current = null;
      if (cancelled.current || chunks.length === 0) { setState('idle'); return; }
      setState('transcribing');
      latest.current.transcribe(new Blob(chunks, { type: media.mimeType || 'audio/webm' }))
        .then((text) => { if (text.trim()) latest.current.onText(text.trim()); })
        .catch((caught) => setError(caught instanceof Error ? caught.message : 'Transcription failed.'))
        .finally(() => setState('idle'));
    };
    media.start();
    setState('recording');
  }, [autoStopSilenceMs, maxSeconds, stop]);

  useEffect(() => () => {
    cancelled.current = true;
    if (recorder.current?.state === 'recording') recorder.current.stop();
    cleanup.current?.();
  }, []);

  return { state, error, start, stop, cancel };
}

/** Plays synthesised speech; one utterance at a time. */
export function useSpeechPlayback(synthesize: (text: string, signal: AbortSignal) => Promise<Blob>) {
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const abort = useRef<AbortController | null>(null);
  const url = useRef<string | null>(null);
  const synth = useRef(synthesize);
  useEffect(() => { synth.current = synthesize; });

  const stop = useCallback(() => {
    abort.current?.abort();
    audio.current?.pause();
    audio.current = null;
    if (url.current) { URL.revokeObjectURL(url.current); url.current = null; }
    setPlaying(false);
  }, []);

  /** Resolves when playback ends (or fails / is stopped). */
  const play = useCallback(async (text: string): Promise<void> => {
    stop();
    setError(null);
    const controller = new AbortController();
    abort.current = controller;
    setPlaying(true);
    try {
      const blob = await synth.current(text, controller.signal);
      if (controller.signal.aborted) return;
      const objectUrl = URL.createObjectURL(blob);
      url.current = objectUrl;
      const element = new Audio(objectUrl);
      audio.current = element;
      await new Promise<void>((resolve, reject) => {
        element.onended = () => resolve();
        element.onerror = () => reject(new Error('Audio playback failed.'));
        element.play().catch(reject);
        controller.signal.addEventListener('abort', () => resolve());
      });
    } catch (caught) {
      if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : 'Could not play audio.');
    } finally {
      if (abort.current === controller) stop();
    }
  }, [stop]);

  useEffect(() => stop, [stop]);

  return { playing, error, play, stop };
}
