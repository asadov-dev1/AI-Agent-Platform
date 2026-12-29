'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage, formatDate } from '@/components/ui/panel';
import {
  checkHealth, deleteCredentials, getConnection, listInstalls, oauthStart,
  setApiKey as putApiKey, setOAuth2Credentials, setInstallEnabled,
  type Install,
} from '@/lib/api/marketplace';
import { useAction, useLoader } from '@/lib/use-loader';
import { common, integrations as it } from '@/lib/i18n';

const PENDING_OAUTH_KEY = 'pending_oauth_install_id';

function statusTone(status: string): string {
  if (status === 'enabled') return 'ok';
  if (status === 'suspended') return 'bad';
  return 'neutral';
}

function healthTone(health: string | null): string {
  if (health === 'healthy') return 'ok';
  if (health === 'unhealthy') return 'bad';
  return 'warn';
}

function healthLabel(health: string | null): string {
  if (health === 'healthy') return it.health.healthy;
  if (health === 'unhealthy') return it.health.unhealthy;
  return it.health.unknown;
}

function installStatusLabel(status: string): string {
  if (status === 'enabled') return it.statusLabels.enabled;
  if (status === 'suspended') return it.statusLabels.suspended;
  return it.statusLabels.disabled;
}

function IntegrationCard({ install, onChange }: { install: Install; onChange: () => Promise<void> }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [apiKey, setApiKey] = useState('');
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const conn = useLoader((req) => getConnection(req, install.id), [install.id]);
  const { busy, act } = useAction(setError);

  const enabled = install.status === 'enabled';
  const suspended = install.status === 'suspended';
  const c = conn.data;
  const authType = c?.auth_type ?? null;
  const isConnected = c?.connected ?? false;
  const health = c?.health_status ?? install.health_status;

  const saveApiKey = async () => {
    setError(null); setNotice(null);
    const key = apiKey.trim();
    if (key.length < 8) { setError(it.apiKeyTooShort); return; }
    if (await act(() => putApiKey(r, install.id, key))) {
      setApiKey('');
      await conn.reload();
      setNotice(it.apiKeySaved);
    }
  };

  const saveOAuth2 = async () => {
    setError(null); setNotice(null);
    const id = clientId.trim();
    const secret = clientSecret.trim();
    if (!id || !secret) { setError(it.oauthCredentialsMissing); return; }
    if (await act(() => setOAuth2Credentials(r, install.id, id, secret))) {
      setClientId(''); setClientSecret('');
      await conn.reload();
      setNotice(it.oauthCredentialsSaved);
    }
  };

  const removeCredentials = async () => {
    setError(null); setNotice(null);
    if (!window.confirm(it.removeCredentialsConfirm)) return;
    if (await act(() => deleteCredentials(r, install.id))) {
      await conn.reload();
      setNotice(it.credentialsRemoved);
    }
  };

  const connectOAuth = async () => {
    setError(null); setNotice(null);
    const redirectUri = `${window.location.origin}/integrations/callback`;
    sessionStorage.setItem(PENDING_OAUTH_KEY, String(install.id));
    try {
      const result = await oauthStart(r, install.id, redirectUri);
      if (typeof result?.authorize_url !== 'string' || !/^https?:\/\//i.test(result.authorize_url)) {
        sessionStorage.removeItem(PENDING_OAUTH_KEY);
        setError(it.oauthStartFailed);
        return;
      }
      window.location.assign(result.authorize_url);
    } catch (e) {
      sessionStorage.removeItem(PENDING_OAUTH_KEY);
      setError(e instanceof Error ? e.message : it.oauthStartError);
    }
  };

  const runHealthCheck = async () => {
    setError(null); setNotice(null);
    if (await act(() => checkHealth(r, install.id))) {
      await conn.reload();
      setNotice(it.healthCheckDone);
    }
  };

  const toggleEnabled = async () => {
    setError(null); setNotice(null);
    if (await act(() => setInstallEnabled(r, install.id, !enabled))) {
      await onChange();
      setNotice(enabled ? it.disabledNoticeSaved : it.enabledNotice);
    }
  };

  const dirtyOAuth = clientId.trim() !== '' || clientSecret.trim() !== '';

  return (
    <Card title={install.listing_name}>
      <div className="panel-row" style={{ gap: '0.5rem', flexWrap: 'wrap', alignItems: 'center' }}>
        <span className={`sa-badge ${statusTone(install.status)}`}>{installStatusLabel(install.status)}</span>
        {authType ? <Badge value={authType} /> : null}
        <span className={`sa-badge ${isConnected ? 'ok' : 'neutral'}`}>{isConnected ? it.connected : it.disconnected}</span>
        <span className={`sa-badge ${healthTone(health)}`}>{healthLabel(health)}</span>
        {c?.expires_at ? <span className="panel-muted">· {it.expires} {formatDate(c.expires_at)}</span> : null}
      </div>
      {c?.hint ? <p className="panel-muted">{it.keyHint} <code className="panel-mono">{c.hint}</code></p> : null}
      {c?.health_detail ? <p className="panel-muted">{it.healthDetail} {c.health_detail}</p> : null}

      <ErrorNote message={error ?? conn.error} />
      {notice ? <div className="sa-notice" role="status">{notice}</div> : null}
      {conn.loading && !c ? <Loading what={it.loadingConnections} /> : null}

      {!enabled ? (
        <p className="panel-muted">
          {suspended ? it.suspendedNotice : it.disabledNotice}
        </p>
      ) : null}

      {authType === 'api_key' ? (
        <>
          <label className="sa-field-label" htmlFor={`apikey-${install.id}`}>{it.apiKeyLabel}</label>
          <input
            id={`apikey-${install.id}`}
            className="sa-field-control"
            type="password"
            autoComplete="off"
            value={apiKey}
            disabled={!enabled || busy}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder={isConnected ? it.apiKeyPlaceholderNew : it.apiKeyPlaceholder}
          />
          <div className="panel-row" style={{ gap: '0.5rem', flexWrap: 'wrap', marginTop: '0.5rem' }}>
            <button type="button" className="button-secondary" disabled={busy || !enabled || !apiKey.trim()} onClick={() => void saveApiKey()}>{common.save}</button>
          </div>
        </>
      ) : authType === 'oauth2' ? (
        <>
          <div className="panel-row" style={{ gap: '0.75rem', flexWrap: 'wrap' }}>
            <label className="panel-stack" htmlFor={`oauth-id-${install.id}`}>
              <span className="sa-field-label">Client ID</span>
              <input
                id={`oauth-id-${install.id}`}
                className="sa-field-control"
                value={clientId}
                disabled={!enabled || busy}
                onChange={(e) => setClientId(e.target.value)}
                placeholder="OAuth client ID"
              />
            </label>
            <label className="panel-stack" htmlFor={`oauth-secret-${install.id}`}>
              <span className="sa-field-label">Client Secret</span>
              <input
                id={`oauth-secret-${install.id}`}
                className="sa-field-control"
                type="password"
                autoComplete="off"
                value={clientSecret}
                disabled={!enabled || busy}
                onChange={(e) => setClientSecret(e.target.value)}
                placeholder="OAuth client secret"
              />
            </label>
          </div>
          <div className="panel-row" style={{ gap: '0.5rem', flexWrap: 'wrap', marginTop: '0.5rem' }}>
            <button type="button" className="button-secondary" disabled={busy || !enabled || !clientId.trim() || !clientSecret.trim()} onClick={() => void saveOAuth2()}>{common.save}</button>
            <button type="button" className="button-primary panel-button-sm" disabled={busy || !enabled || dirtyOAuth} onClick={() => void connectOAuth()}>
              OAuth orqali ulash
            </button>
          </div>
          {dirtyOAuth ? <p className="panel-muted">{it.oauthSaveFirst}</p> : null}
        </>
      ) : authType === 'none' ? (
        <p className="panel-muted">{it.noKeyNeeded}</p>
      ) : null}

      <div className="panel-row" style={{ gap: '0.5rem', marginTop: '0.75rem', flexWrap: 'wrap' }}>
        {!suspended ? (
          <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void toggleEnabled()}>
            {enabled ? it.disable : it.enable}
          </button>
        ) : null}
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !enabled || !isConnected} onClick={() => void runHealthCheck()}>
          {it.healthCheck}
        </button>
        {c?.hint ? (
          <button type="button" className="button-secondary panel-button-sm sa-danger" disabled={busy} onClick={() => void removeCredentials()}>
            {it.removeCredentials}
          </button>
        ) : null}
      </div>
    </Card>
  );
}

export function IntegrationsPanel(): ReactElement {
  const installs = useLoader((req) => listInstalls(req));

  if (installs.loading && !installs.data) return <Loading what={it.loading} />;
  if (installs.error && !installs.data) {
    return (
      <PanelPage title={it.title}>
        <ErrorNote message={installs.error} />
      </PanelPage>
    );
  }

  const integrationInstalls = (installs.data ?? []).filter((i) => i.kind === 'integration');

  return (
    <PanelPage
      title={it.title}
      description={it.description}
      actions={
        <button type="button" className="button-secondary panel-button-sm" onClick={() => void installs.reload()}>
          {common.refresh}
        </button>
      }
    >
      <ErrorNote message={installs.error} />
      {integrationInstalls.length === 0 ? (
        <Empty>{it.empty}</Empty>
      ) : (
        <div className="panel-stack">
          {integrationInstalls.map((install) => (
            <IntegrationCard key={install.id} install={install} onChange={installs.reload} />
          ))}
        </div>
      )}
    </PanelPage>
  );
}
