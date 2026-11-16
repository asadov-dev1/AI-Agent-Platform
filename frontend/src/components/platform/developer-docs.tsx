'use client';

import { useMemo, type ReactElement } from 'react';

import { Badge, Card, ErrorNote, Loading } from '@/components/ui/panel';
import { buildApiUrl } from '@/lib/api/client';
import { getPublicOpenApi, type OpenApiDocument } from '@/lib/api/developer';
import { useLoader } from '@/lib/use-loader';

export interface EndpointRow { method: string; path: string; scope: string | null; summary: string }

/** Flattens the public OpenAPI document into rows grouped by resource, in a stable order. */
export function groupEndpoints(doc: OpenApiDocument): Array<{ resource: string; rows: EndpointRow[] }> {
  const groups = new Map<string, EndpointRow[]>();
  for (const [path, ops] of Object.entries(doc.paths)) {
    for (const [method, op] of Object.entries(ops)) {
      const scope = op['x-required-scope'];
      const resource = scope ? scope.split(':')[0] : 'public';
      const rows = groups.get(resource) ?? [];
      rows.push({ method: method.toUpperCase(), path, scope, summary: op.summary ?? '' });
      groups.set(resource, rows);
    }
  }
  return [...groups.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([resource, rows]) => ({ resource, rows: rows.sort((x, y) => x.path.localeCompare(y.path) || x.method.localeCompare(y.method)) }));
}

function Code({ children, label }: { children: string; label: string }): ReactElement {
  return <pre className="panel-pre" aria-label={label}><code>{children}</code></pre>;
}

export function DeveloperDocs(): ReactElement {
  const spec = useLoader((r) => getPublicOpenApi(r));
  const groups = useMemo(() => (spec.data ? groupEndpoints(spec.data) : []), [spec.data]);
  const base = buildApiUrl('');

  return (
    <div className="panel-stack">
      <Card title="Authentication">
        <p>Create an API key under <strong>API keys</strong>, then send it as a bearer token. Keys act as you, limited to the scopes you grant, and cannot manage keys or webhooks.</p>
        <Code label="curl example">{`curl ${base}/api/v1/public/me \\\n  -H "Authorization: Bearer $AIAGENT_API_KEY"`}</Code>
        <p className="panel-muted">Errors are JSON: <code>{'{"error": "code", "message": "…"}'}</code>. 401 = bad/expired/revoked key, 403 = missing scope, 429 = rate limit (honour <code>Retry-After</code>).</p>
      </Card>
      <Card title="Python SDK, CLI and MCP server">
        <Code label="python install">{`pip install ./sdks/python\nexport AIAGENT_API_KEY=aap_...\nexport AIAGENT_BASE_URL=${base}`}</Code>
        <Code label="python usage">{`from aiagent_platform import Client\n\nwith Client() as client:\n    conv = client.conversations.create("Hello")\n    reply = client.conversations.chat(conv.id, "Summarise my goals")\n    print(reply.content)`}</Code>
        <Code label="cli usage">{`aiagent login            # prompts for your password once; stores only a new API key\naiagent ask "What changed this week?"\naiagent workflows run 12 --wait\naiagent mcp serve        # MCP server over stdio for MCP-capable assistants`}</Code>
      </Card>
      <Card title="TypeScript / JavaScript SDK">
        <Code label="typescript install">{`cd sdks/typescript && npm install --no-save typescript && npm run build\nnpm install ./sdks/typescript`}</Code>
        <Code label="typescript usage">{`import { Client } from "aiagent-platform";\n\nconst client = new Client({ apiKey: process.env.AIAGENT_API_KEY!, baseUrl: "${base}" });\nfor await (const ev of client.conversations.chatStream(conv.id, "Hello")) console.log(ev.event, ev.data);`}</Code>
        <p className="panel-muted">Keep keys on the server: a key shipped in a browser bundle is a leaked key.</p>
      </Card>
      <Card title="Verifying webhooks">
        <p>Every delivery carries <code>X-Webhook-Signature: t=&lt;unix&gt;,v1=&lt;hex&gt;</code>, the HMAC-SHA256 of <code>{'`${t}.${rawBody}`'}</code> with your endpoint secret. Verify against the raw body, reject timestamps older than 5 minutes, and de-duplicate on <code>X-Webhook-Id</code> (stable across retries).</p>
        <Code label="webhook verification">{`from aiagent_platform import construct_event\nevent = construct_event(secret, request.headers["X-Webhook-Signature"], request.body)`}</Code>
      </Card>
      <Card title="Endpoint reference">
        <ErrorNote message={spec.error} />
        {spec.loading && !spec.data ? <Loading /> : null}
        {groups.map((g) => (
          <section key={g.resource} aria-label={`${g.resource} endpoints`}>
            <h3 className="panel-card-title">{g.resource}</h3>
            <div className="table-scroll">
              <table className="data-table">
                <thead><tr><th>Method</th><th>Path</th><th>Scope</th><th>Summary</th></tr></thead>
                <tbody>
                  {g.rows.map((row) => (
                    <tr key={`${row.method} ${row.path}`}>
                      <td><Badge value={row.method} /></td>
                      <td><code className="panel-mono">{row.path}</code></td>
                      <td>{row.scope ? <code>{row.scope}</code> : <span className="panel-muted">none</span>}</td>
                      <td>{row.summary}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ))}
      </Card>
    </div>
  );
}
