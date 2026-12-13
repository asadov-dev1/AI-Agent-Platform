'use client';

import { useEffect, useState, type ReactElement } from 'react';

import { getPublicConfig, type PublicConfig } from '@/lib/api/public';

const DISMISS_KEY = 'aiap.dismissed-announcement';

/** Operator announcement / maintenance notice inside the signed-in app.
 * Info and warning messages can be dismissed (remembered per message on
 * this device); critical ones and maintenance notices cannot. */
export function AppAnnouncement(): ReactElement | null {
  const [config, setConfig] = useState<PublicConfig | null>(null);
  const [dismissed, setDismissed] = useState<string | null>(null);
  useEffect(() => {
    const load = () => void getPublicConfig().then((c) => { setDismissed(window.localStorage.getItem(DISMISS_KEY)); setConfig(c); }).catch(() => undefined);
    load();
    const timer = window.setInterval(load, 5 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, []);
  if (!config) return null;
  if (config.maintenance) {
    return <div className="app-announce app-announce-warning" role="status">{config.maintenance_message || 'The platform is undergoing maintenance.'}</div>;
  }
  const a = config.announcement;
  if (!a || a.audience === 'public' || (a.level !== 'critical' && dismissed === a.message)) return null;
  return (
    <div className={`app-announce app-announce-${a.level}`} role={a.level === 'critical' ? 'alert' : 'status'}>
      <span>{a.message}</span>
      {a.level !== 'critical' ? (
        <button type="button" className="app-announce-close" aria-label="Dismiss announcement" onClick={() => { window.localStorage.setItem(DISMISS_KEY, a.message); setDismissed(a.message); }}>×</button>
      ) : null}
    </div>
  );
}
