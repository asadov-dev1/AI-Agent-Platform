'use client';

import { useRouter } from 'next/navigation';
import { useCallback, useEffect, useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { getPushConfig, getSyncChanges, registerDevice } from '@/lib/api/devices';
import {
  SYNC_EVENT, detectPlatform, deviceName, getDeviceUid, getNativeBridge, safeDeepLinkPath,
} from '@/lib/platform/runtime';

interface InstallPromptEvent extends Event {
  prompt(): Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
}

const SYNC_KEY = 'ai_agent_platform_sync_cursor';
const PUSH_OPT_IN_KEY = 'ai_agent_platform_push_opt_in';

function urlBase64ToBytes(value: string): Uint8Array<ArrayBuffer> {
  const padded = (value + '='.repeat((4 - (value.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(padded);
  const out = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
  return out;
}

/** Subscribes this browser to Web Push; returns the subscription JSON or null. */
export async function subscribeWebPush(vapidKey: string): Promise<string | null> {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return null;
  if ((await Notification.requestPermission()) !== 'granted') return null;
  const reg = await navigator.serviceWorker.ready;
  const sub = (await reg.pushManager.getSubscription())
    ?? (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToBytes(vapidKey) }));
  return JSON.stringify(sub);
}

/**
 * One mounted instance per app: service worker, install prompt, offline
 * banner, deep links, device registration and the cross-device sync poll.
 * Identical on web, desktop and mobile -- native shells only inject a bridge.
 */
export function PlatformClient(): ReactElement | null {
  const router = useRouter();
  const { isAuthenticated, requestAuthenticated } = useAuth();
  const [online, setOnline] = useState(true);
  const [installEvent, setInstallEvent] = useState<InstallPromptEvent | null>(null);

  // Service worker (web / PWA only; native shells have their own runtime).
  useEffect(() => {
    if (getNativeBridge() || !('serviceWorker' in navigator)) return;
    void navigator.serviceWorker.register('/sw.js').catch(() => undefined);
  }, []);

  useEffect(() => {
    const update = () => setOnline(navigator.onLine);
    update();
    window.addEventListener('online', update);
    window.addEventListener('offline', update);
    const onPrompt = (e: Event) => { e.preventDefault(); setInstallEvent(e as InstallPromptEvent); };
    window.addEventListener('beforeinstallprompt', onPrompt);
    return () => {
      window.removeEventListener('online', update);
      window.removeEventListener('offline', update);
      window.removeEventListener('beforeinstallprompt', onPrompt);
    };
  }, []);

  // Deep links: native shells (aiagent://...) and service-worker notification clicks.
  useEffect(() => {
    const go = (raw: string) => {
      const path = safeDeepLinkPath(raw);
      if (path) router.push(path);
    };
    getNativeBridge()?.onDeepLink?.(go);
  }, [router]);

  const register = useCallback(async () => {
    const platform = detectPlatform();
    const bridge = getNativeBridge();
    let push: { provider: 'webpush' | 'fcm' | 'apns'; token: string } | null = null;
    try {
      if (bridge?.registerPush) {
        push = await bridge.registerPush();
      } else if (!bridge && window.localStorage.getItem(PUSH_OPT_IN_KEY) === '1' && Notification.permission === 'granted') {
        const cfg = await getPushConfig(requestAuthenticated);
        const token = cfg.enabled && cfg.vapid_public_key ? await subscribeWebPush(cfg.vapid_public_key) : null;
        if (token) push = { provider: 'webpush', token };
      }
    } catch {
      push = null; // push is optional; registration must still succeed
    }
    await registerDevice(requestAuthenticated, {
      device_uid: getDeviceUid(),
      name: deviceName(platform),
      platform,
      app_version: bridge?.appVersion ?? null,
      push_provider: push?.provider ?? 'none',
      push_token: push?.token ?? null,
    });
  }, [requestAuthenticated]);

  useEffect(() => {
    if (isAuthenticated) void register().catch(() => undefined);
  }, [isAuthenticated, register]);

  // Cross-device sync: poll the delta feed; broadcast so open panels reload,
  // and raise a native notification on desktop when new ones arrive.
  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    const tick = async () => {
      if (document.visibilityState !== 'visible' || !navigator.onLine) return;
      try {
        const since = window.localStorage.getItem(SYNC_KEY);
        const changes = await getSyncChanges(requestAuthenticated, since);
        if (cancelled) return;
        window.localStorage.setItem(SYNC_KEY, changes.server_time);
        const total = changes.conversations.length + changes.memories.length + changes.files.length
          + changes.workflows.length + changes.goals.length + changes.notifications.length
          + Object.values(changes.deleted).reduce((n, list) => n + list.length, 0);
        // Panels re-read their list endpoints on this event, so a deletion removes the
        // row, and a truncated delta (has_more) or a purged-tombstone cursor
        // (resync_required) still ends in a correct full reload.
        if (since && (total > 0 || changes.has_more || changes.resync_required)) {
          window.dispatchEvent(new CustomEvent(SYNC_EVENT, { detail: changes }));
        }
        const bridge = getNativeBridge();
        if (since && bridge?.notify) {
          for (const n of changes.notifications.slice(0, 3)) bridge.notify(n.title, '', `/notifications#${n.id}`);
        }
      } catch { /* offline or session expired: next tick retries */ }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), 30000);
    const onVisible = () => void tick();
    document.addEventListener('visibilitychange', onVisible);
    return () => { cancelled = true; window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible); };
  }, [isAuthenticated, requestAuthenticated]);

  if (online && !installEvent) return null;
  return (
    <div className="platform-banner" role="status" aria-live="polite">
      {!online ? <span>You are offline. Reconnect to send messages or upload files; nothing you do offline is queued.</span> : null}
      {online && installEvent ? (
        <>
          <span>Install AI Agent Platform for quick access.</span>
          <button type="button" className="button-primary panel-button-sm" onClick={() => { void installEvent.prompt().finally(() => setInstallEvent(null)); }}>Install</button>
          <button type="button" className="button-quiet panel-button-sm" onClick={() => setInstallEvent(null)}>Not now</button>
        </>
      ) : null}
    </div>
  );
}
