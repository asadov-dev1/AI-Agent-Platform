'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';
import { subscribeWebPush } from '@/components/platform/platform-client';
import { getPushConfig, listDevices, registerDevice, revokeDevice } from '@/lib/api/devices';
import { detectPlatform, deviceName, getDeviceUid, getNativeBridge } from '@/lib/platform/runtime';
import { useAction, useLoader } from '@/lib/use-loader';

export function DevicesPanel(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const devices = useLoader((r) => listDevices(r), [], 20000);
  const { busy, act } = useAction(setActionError);
  const myUid = typeof window === 'undefined' ? null : getDeviceUid();

  const enablePush = async () => {
    setNotice(null);
    const ok = await act(async () => {
      const cfg = await getPushConfig(requestAuthenticated);
      if (!cfg.enabled || !cfg.vapid_public_key) throw new Error('Push notifications are not enabled on this server.');
      const token = await subscribeWebPush(cfg.vapid_public_key);
      if (!token) throw new Error('Notification permission was not granted or is unsupported in this browser.');
      window.localStorage.setItem('ai_agent_platform_push_opt_in', '1');
      const platform = detectPlatform();
      await registerDevice(requestAuthenticated, {
        device_uid: getDeviceUid(), name: deviceName(platform), platform, push_provider: 'webpush', push_token: token,
      });
    });
    if (ok) { setNotice('Push notifications enabled for this device.'); await devices.reload(); }
  };

  const revoke = async (id: number) => {
    if (await act(() => revokeDevice(requestAuthenticated, id))) await devices.reload();
  };

  return (
    <PanelPage
      title="Devices"
      description="Browsers, desktop and mobile apps signed in to your account. Revoking a device stops its push notifications."
      actions={getNativeBridge() ? null : (
        <button type="button" className="button-secondary panel-button-sm" onClick={() => void enablePush()} disabled={busy}>
          Enable push on this device
        </button>
      )}
    >
      <ErrorNote message={actionError ?? devices.error} />
      {notice ? <p role="status">{notice}</p> : null}
      <Card title="Registered devices">
        {devices.loading && !devices.data ? <Loading /> : null}
        {devices.data && devices.data.length === 0 ? <Empty>No devices registered yet.</Empty> : null}
        {devices.data?.map((d) => (
          <div key={d.id} className="panel-row">
            <div>
              <strong>{d.name}</strong> {d.device_uid === myUid ? <Badge value="this device" /> : null}
              <div className="panel-muted">
                {d.platform}{d.app_version ? ` · v${d.app_version}` : ''} · push: {d.push_provider} · last seen {formatDate(d.last_seen_at)}
              </div>
            </div>
            <button type="button" className="button-quiet panel-button-sm" onClick={() => void revoke(d.id)} disabled={busy}>
              Revoke
            </button>
          </div>
        ))}
      </Card>
    </PanelPage>
  );
}
