# aiagent-platform (TypeScript / JavaScript SDK)

Zero runtime dependencies; uses the platform `fetch`, `FormData` and WebCrypto (Node 18+, browsers, edge).
**Keep API keys server-side**: a key in a browser bundle is a leaked key.

```bash
cd sdks/typescript && npm install --no-save typescript && npm run build   # then: npm install ./sdks/typescript
```

```ts
import { Client, PermissionDeniedError } from "aiagent-platform";

const client = new Client({ apiKey: process.env.AIAGENT_API_KEY!, baseUrl: "https://your-host" });
const conv = await client.conversations.create("Hello");
const reply = await client.conversations.chat(conv.id, "Summarise the open goals"); // send + wait
// Retry-safe: the same key returns the first result instead of acting twice.
await client.conversations.send(conv.id, "hi", { idempotencyKey: crypto.randomUUID() });
await client.workflows.runGoal("Ship the release notes", { idempotencyKey: crypto.randomUUID() });
for await (const ev of client.conversations.chatStream(conv.id, "And the risks?")) console.log(ev.event, ev.data);
```

Typed errors (`AuthenticationError`, `PermissionDeniedError`, `RateLimitError`, ...); 429 is retried after
`Retry-After`; idempotent requests are retried on 502/503/504.

Webhooks (verify the RAW body, de-duplicate on `X-Webhook-Id`):

```ts
import { constructEvent } from "aiagent-platform";
const event = await constructEvent(secret, req.headers["x-webhook-signature"], rawBody);
```

Tests: `npm test` (unit, fake fetch) and `tests/integration/test_ts_sdk_e2e.py` (live server).
Key and webhook management needs an interactive login and lives in the developer portal, the Python
`ManagementClient` or the `aiagent` CLI.
