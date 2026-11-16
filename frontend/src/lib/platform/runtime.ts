// Shared runtime detection for web / PWA / desktop (Electron) / mobile (Capacitor).
// Native shells load this same web app and inject a bridge; business logic
// stays here so there is one implementation for every client.

export type ClientPlatform = 'web' | 'android' | 'ios' | 'windows' | 'macos' | 'linux';

export interface NativeBridge {
  kind: 'electron' | 'capacitor';
  platform: ClientPlatform;
  appVersion?: string;
  /** Persistent, OS-protected storage for the refresh token. */
  secureGet(key: string): Promise<string | null>;
  secureSet(key: string, value: string): Promise<void>;
  secureRemove(key: string): Promise<void>;
  /** Show an OS notification (desktop). */
  notify?(title: string, body: string, url: string): void;
  /** Subscribe to deep links (aiagent://path) -> in-app path. */
  onDeepLink?(handler: (path: string) => void): void;
  /** Native push token registration (mobile). */
  registerPush?(): Promise<{ provider: 'fcm' | 'apns'; token: string } | null>;
}

declare global {
  interface Window {
    aiAgentNative?: NativeBridge;
  }
}

interface CapacitorGlobal {
  isNativePlatform(): boolean;
  getPlatform(): string;
  Plugins?: Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
}

// Capacitor injects its runtime into the remote-loaded app; adapt its
// plugins to the same NativeBridge contract the desktop preload exposes.
function buildCapacitorBridge(cap: CapacitorGlobal): NativeBridge {
  const plugins = cap.Plugins ?? {};
  const secure = plugins.SecureStoragePlugin;
  return {
    kind: 'capacitor',
    platform: cap.getPlatform() === 'ios' ? 'ios' : 'android',
    async secureGet(key) {
      try { return (await secure.get({ key })).value ?? null; } catch { return null; }
    },
    async secureSet(key, value) { await secure.set({ key, value }); },
    async secureRemove(key) { try { await secure.remove({ key }); } catch { /* absent */ } },
    onDeepLink(handler) {
      plugins.App?.addListener('appUrlOpen', (e: { url: string }) => {
        const path = safeDeepLinkPath(e.url);
        if (path) handler(path);
      });
    },
    async registerPush() {
      const push = plugins.PushNotifications;
      if (!push) return null;
      const perm = await push.requestPermissions();
      if (perm.receive !== 'granted') return null;
      return new Promise((resolve) => {
        push.addListener('registration', (t: { value: string }) =>
          resolve({ provider: cap.getPlatform() === 'ios' ? 'apns' : 'fcm', token: t.value }));
        push.addListener('registrationError', () => resolve(null));
        push.addListener('pushNotificationActionPerformed', (a: { notification: { data?: { url?: string } } }) => {
          const path = safeDeepLinkPath(a.notification.data?.url ?? '/notifications');
          if (path) window.location.assign(path);
        });
        void push.register();
      });
    },
  };
}

export function getNativeBridge(): NativeBridge | null {
  if (typeof window === 'undefined') return null;
  if (window.aiAgentNative) return window.aiAgentNative;
  const cap = (window as unknown as { Capacitor?: CapacitorGlobal }).Capacitor;
  if (cap?.isNativePlatform()) {
    window.aiAgentNative = buildCapacitorBridge(cap);
    return window.aiAgentNative;
  }
  return null;
}

export function detectPlatform(): ClientPlatform {
  const bridge = getNativeBridge();
  if (bridge) return bridge.platform;
  return 'web';
}

const UID_KEY = 'ai_agent_platform_device_uid';

export function getDeviceUid(): string {
  let uid = window.localStorage.getItem(UID_KEY);
  if (!uid || !/^[A-Za-z0-9_-]{16,64}$/.test(uid)) {
    uid = crypto.randomUUID().replace(/-/g, '') + 'x';
    window.localStorage.setItem(UID_KEY, uid);
  }
  return uid;
}

export function deviceName(platform: ClientPlatform): string {
  const label = { web: 'Web browser', android: 'Android', ios: 'iOS', windows: 'Windows', macos: 'macOS', linux: 'Linux' }[platform];
  return `${label}${platform === 'web' ? ` (${navigator.platform || 'unknown'})` : ''}`.slice(0, 120);
}

/** Sent with login so the refresh session is bound to this installation. */
export function currentDeviceIdentity(): { device_uid: string; name: string; platform: ClientPlatform; app_version?: string } {
  const platform = detectPlatform();
  const version = getNativeBridge()?.appVersion;
  return { device_uid: getDeviceUid(), name: deviceName(platform), platform, ...(version ? { app_version: version } : {}) };
}

/** Deep links must stay inside the app: only same-origin relative paths pass. */
export function safeDeepLinkPath(raw: string): string | null {
  try {
    const url = new URL(raw, 'https://app.invalid');
    const path = raw.startsWith('aiagent://') ? `/${url.host}${url.pathname}`.replace(/\/+/g, '/') + url.search + url.hash : raw;
    if (!path.startsWith('/') || path.startsWith('//') || path.includes('\\')) return null;
    return path;
  } catch {
    return null;
  }
}

/** Dispatched on window when the sync feed reports changes from other devices. */
export const SYNC_EVENT = 'ai-agent-sync';
