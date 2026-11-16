# Platform features — API, security model, testing

All routes are under `/api/v1`, require `Authorization: Bearer <access token>`
unless noted, return `{"error": <code>, "message": <text>}` on failure, and use
keyset pagination (`before_id`, `limit`) on lists. Interactive docs are served at
`/docs` outside production only.

## Identity and administration
| Route | Notes |
|---|---|
| `GET /auth/me` | role + permissions of the caller |
| `GET /admin/overview`, `GET /admin/metrics/summary` | `admin:system:read`, `admin:metrics:read` |
| `GET /admin/users`, `PATCH /admin/users/{id}` | `admin:users:read/write`; the last active admin cannot be removed; disabling revokes refresh tokens |
| `GET/PUT /admin/users/{id}/quota` | `admin:quotas:write`; null = inherit default, 0 = unlimited |
| `GET /admin/audit-logs` | `admin:audit:read`; filters `actor_user_id`, `action`, `outcome`, `since_hours` |
| `GET /usage/quota` | the caller's own limits and consumption |
| `GET /metrics` (no `/api/v1`) | Prometheus; `Authorization: Bearer $METRICS_TOKEN`; 404 if unset |

## Chat, models, agents, tools
`GET /models` (tiers, prices, fallbacks) · `GET /agents` (built-in + own custom + installed) · `GET /tools` ·
`POST /conversations/{id}/messages` (`file_ids`, `preferred_agent_id` incl. `custom:<id>`, `preferred_model`) ·
`POST /executions/{id}/cancel` · `GET /approvals`, `POST /approvals/{id}/approve|reject`.

## Files, memory, notifications
`POST/GET /projects/{id}/files` · `GET/DELETE /files/{id}` · `GET /files/{id}/content|text` ·
`GET/POST/DELETE /memories`, `POST /memories/search` · `GET /notifications`, `/unread-count`, `/stream` (SSE, resume with `Last-Event-ID`), `POST /notifications/{id}/read`, `/read-all`.

## Agents marketplace, workflows, evaluations
`/agents/custom[...]` (CRUD, `/publish`, `/unpublish`) · `/marketplace/agents[...]` (list, install/uninstall) ·
`/agents/moderation/pending|{id}/review` (`admin:agents:moderate`) ·
`/workflows[...]`, `POST /workflows/{id}/runs`, `/workflow-runs[...]` (`POST /workflow-runs/{id}/retry` re-queues a failed run, keeping completed steps; `/cancel`) ·
`/evaluations/suites[...]`, `POST /evaluations/suites/{id}/runs`, `/evaluations/suites/{id}/leaderboard`, `/evaluations/runs[...]`.

## Security model (summary)
- **Authorization** is enforced in services/repositories: every resource query is scoped to the owner or to project membership; foreign ids answer 404. Platform permissions gate cross-user operations; denials are audited.
- **Uploads**: type from content (PDF/PNG/JPEG signatures, strict UTF-8 text allow-list); name/extension mismatches rejected; server-generated storage keys; downloads are `attachment` + `nosniff` + `CSP: sandbox`; per-route body limit.
- **Tools**: schema-validated arguments; execution context from DB rows, never model output; approval-gated tools denied without a human; `http_fetch` pins the vetted public IP (SSRF/rebinding), https-only, no redirects, bounded body.
- **Prompt injection**: file text, memories, web content and tool results are wrapped as labelled data; custom agents run under a fixed platform preamble, an explicit tool allow-list, and moderation before others can run them.
- **Secrets**: audit details and notification bodies go through the credential sanitizer; `/metrics` is token-protected and carries no user content.

## Testing
```
. scripts/testenv.sh                  # points DATABASE_URL/REDIS_URL at aiagent_test + Redis 14/15
.venv/bin/python -m pytest tests migration_tests -q
cd frontend && npx tsc --noEmit && npm run lint && npm test && npm run build
PLAYWRIGHT_SKIP_WEBSERVER=1 npx playwright test tests/platform-pages.spec.ts   # needs the stack + `next start -p 3000`
```
Never run pytest against the live `.env` (the suite truncates tables). LLM and embedding providers are blocked/stubbed in tests.
