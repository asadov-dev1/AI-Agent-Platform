'use client';

import { useEffect, useState, type ReactElement } from 'react';

import { getPublicConfig, type PublicConfig } from '@/lib/api/public';

/** Operator announcement / maintenance notice from /api/v1/public/config. */
export function AnnouncementBar(): ReactElement | null {
  const [config, setConfig] = useState<PublicConfig | null>(null);
  useEffect(() => { void getPublicConfig().then(setConfig).catch(() => undefined); }, []);
  if (!config) return null;
  if (config.maintenance) {
    return <div className="mk-announce mk-announce-warning" role="status">{config.maintenance_message || 'The platform is undergoing maintenance.'}</div>;
  }
  if (!config.announcement || config.announcement.audience === 'app') return null;
  return <div className={`mk-announce mk-announce-${config.announcement.level}`} role="status">{config.announcement.message}</div>;
}
