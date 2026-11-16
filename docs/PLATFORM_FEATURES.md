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

## Autonomous goal runs (Phase 2)

`POST /api/v1/workflow-runs/goal` `{goal, project_id?, budget?}` queues a run with
`trigger='goal'` (no stored workflow). The `workflow_run` job handler:

1. **Plans** (`app/agents/planner.py`): one LLM call decomposes the goal into a
   `WorkflowDefinition` DAG, delegating each step to an agent from the user's own
   catalog (`AgentCatalogService.list_usable`). An invalid plan is repaired once,
   then the run fails (`Planning failed: ...`); no default plan is invented.
2. **Shares context**: every delegated agent receives the goal, the live plan and
   recalled project memory (delimited as data). The outcome of a successful run is
   saved back as a `summary` memory for the project.
3. **Reviews**: a step with `review: {criteria, max_revisions}` is checked by an
   independent critic (`Reviewer`) that is given the platform's own tool-call record
   as evidence. A rejection re-runs the step with the feedback, up to `max_revisions`;
   then the step fails.
4. **Enforces budgets** before each wave and each revision: `max_tokens`,
   `max_duration_seconds` (absolute `deadline_at`), user quota. Ceilings/defaults:
   `GOAL_*` settings; concurrent goal runs per user: `GOAL_MAX_ACTIVE_RUNS_PER_USER`.
   Cancellation uses the existing run cancel. Steps already in flight when a token
   budget is reached may overshoot by their own usage.
5. **Recovers**: plan and step outputs are durable; `POST /workflow-runs/{id}/retry`
   (optional `{budget}`) and the stale-job reaper resume without re-planning or
   re-running completed steps. Every plan, delegation, review verdict, budget stop and
   resume is appended to `workflow_runs.decisions`.

Frontend: `/goals` (plan, per-step status/review, budget meter, decision log, cancel,
resume). Migration `c2d6e5f7a8b9`.

### Autonomous execution control (Phase 2, checkpoint 2)

Migration `d3e7f6a8b9c0` adds statuses `planned` and `paused`, `attempt`
(fencing token), `pause_requested` and `config` to `workflow_runs`.

* **Plan approval** (default on, `GOAL_REQUIRE_PLAN_APPROVAL`, per run
  `require_plan_approval`): after planning the job ends and the run parks in
  `planned`; no worker waits. The request is a `tool_approvals` row
  (`tool_id='goal.plan'`, expiry `GOAL_PLAN_APPROVAL_TTL_SECONDS`, id in
  `config.plan_approval_id`). Decide via `POST /api/v1/approvals/{id}/approve|reject`
  or `POST /api/v1/workflow-runs/{id}/plan/approve|reject`; approve re-queues,
  reject cancels. `PUT /api/v1/workflow-runs/{id}/plan` replaces the steps
  (validated like a workflow) and issues a fresh approval, so an approval always
  matches the plan the user saw.
* **Pause / resume**: `POST .../pause` parks a queued run at once, a running run
  at its next safe point (steps in flight finish and are kept; not mid-step).
  `POST .../resume` re-queues; time left when parked is preserved
  (`config.seconds_left`), so waiting never burns the deadline.
* **Fencing**: every (re)queue bumps `attempt`; the job payload carries it and all
  worker writes are conditional on it. A stale worker (superseded, cancelled) stops
  at its next wave check and changes nothing. Tool side effects already in flight
  inside a step cannot be recalled (at-least-once, as before).
* **Budgets** are cumulative across planning, steps, critics, merger and retries:
  tokens, deadline and `max_cost_usd` (`GOAL_MAX_COST_USD` ceiling; needs
  `MODEL_PRICING`, an unpriced model counts as 0).
* **Multi-model critic**: `critic_model` per run or `GOAL_CRITIC_MODEL`; a different
  provider via `GOAL_CRITIC_BASE_URL` + `GOAL_CRITIC_API_KEY` (own key, required
  together). Critic sees only task, draft and the platform's tool record. If it fails,
  the review retries on the primary provider with `GOAL_CRITIC_FALLBACK_MODEL`
  (decision labelled `critic: fallback`); if that fails too the review is skipped.
* **Collaboration**: delegated agents get only the goal, their own role, their
  dependencies and project memory (no sibling/downstream plan). A step that fails
  with a provider/tool error is re-delegated once to `GOAL_FALLBACK_AGENT_ID`.
  Several independent final branches are merged by an evidence-based review
  (`app/agents/merger.py`): conflicts are listed, resolved in favour of successful
  tool evidence, else reported unresolved; failure falls back to concatenation.
* Frontend `/goals`: plan editor (agent, instructions, dependencies, critic),
  approve/reject, live progress, agent-activity table, execution history,
  pause/resume/cancel/retry, merged result with conflicts.

Not done / limits: pause is cooperative (between waves); parked runs are not
auto-expired; verified only with mocked wire transport and scripted LLMs, no live
provider call; no Playwright E2E for the new UI.


## AI Research Lab (Phase 3)

A research question becomes a saved, resumable, cited report. It is a layer over the
goal-run system -- **no second execution engine**: a research is one
`research_sessions` row plus the goal run (`research_sessions.run_id`,
`config.mode = "research"`) that executes it. Plan approval/editing, pause, resume,
retry, cancel, budgets, quotas, the job/outbox hand-off, project memory (recall and
outcome saving) and notifications are the goal-run ones; the UI drives them through
the existing `/api/v1/workflow-runs/{run_id}/...` endpoints.

1. **Planning** (`app/agents/research_planner.py`): one LLM call proposes 2-10
   subquestions by `depth` (quick/standard/deep; capped by `RESEARCH_MAX_SUBQUESTIONS`
   and `WORKFLOW_MAX_STEPS`); invalid output is repaired once, then planning fails (no
   invented plan). The DAG is built deterministically: one **Source Scout**
   (`source_scout_agent`) step per subquestion, then a **Fact Checker**
   (`fact_checker_agent`) step depending on all of them; every step carries a critic
   review that checks claims against the tool-call record. The plan is an ordinary
   `WorkflowDefinition`, so the user edits/approves it like any goal plan.
2. **Source discovery**: new tools `web_search` (low risk; SearXNG or Brave, chosen by
   the operator -- `RESEARCH_SEARCH_*`; unconfigured = a clear error, never invented
   results; research start is refused with 409) and `web_read` (medium risk, no per-call
   approval; reuses the SSRF-hardened fetch path of `http_fetch`, now shared as
   `fetch_public_page`). Only the two research agents are granted them. The worker
   parses the tools' output from the platform's own tool-call record
   (`app/research/wire.py`, `app/workers/research_support.py`) into `research_sources`:
   URL, title, publication date (provider metadata or the page's own meta tags, never
   guessed), snippet, stored text, deduplicated per research by canonical-URL hash
   (scheme/`www`/tracking params/fragment/query order ignored) with every discovery
   (step, tool, query) kept as `provenance`. Sources appear live while agents work.
3. **Verification** (`app/research/verification.py`, deterministic): an analyst model
   proposes claims, each citing sources by id with a verbatim quote. A citation survives
   only if the source is in this research's library **and the quote occurs in the stored
   text**; otherwise it is dropped and counted. Status from evidence alone:
   `unsupported` (no surviving citation), `contradicted` (a surviving contradicting
   citation), `outdated` (time-sensitive and newest dated support older than
   `RESEARCH_OUTDATED_AFTER_DAYS`), `single_source`, `verified` (>= 2 independent
   sources: different registrable domains and different page content). A critic
   (`EvidenceChallenger`, on the configured critic model/provider) attacks weak evidence;
   its concerns annotate claims but never change a status.
4. **Report**: structured JSON (`research_sessions.report`) -> one document model
   (`app/research/report.py`): key findings, findings by section, conflicting evidence
   (both sides quoted, reported as unresolved), unsupported claims (listed, excluded),
   open questions, critic review, limitations, numbered sources. Claims are labelled
   Fact / Estimate with their verification status; inline `[n]` citations are exactly a
   claim's verified supporting sources. If the analyst fails or no sources were
   collected the run **fails** with the reason (`report_status = failed`); a retry
   re-runs only the report, not the finished steps.
5. **Workspace**: history/search (`GET /api/v1/research?q=`), saved reports, source
   library and claim search across all of a user's research (PostgreSQL full-text over
   generated tsvector columns: `GET /research/sources?q=&domain=`, `GET /research/claims?q=&status=`,
   `GET /research/sources/{id}` for the stored text), export
   `GET /research/{id}/export?format=md|docx|pdf` (python-docx, reportlab; PDF uses
   DejaVu Sans when installed -- added to the runtime image -- else Latin-1 only),
   `POST /research/{id}/update` (new research linked by `parent_id`; the earlier library
   is carried over, marked, and the agents are told to re-check rather than trust it).
6. **Frontend** `/research`: new-research form, history, live progress (the shared
   goal-run view: plan editor/approval, steps, controls, plus a live source list),
   cited report with clickable citations, evidence viewer (verified quotes highlighted
   in the stored source), library search, export buttons, update/rename/delete.

Config: `RESEARCH_*` in `.env.example`. Tables/migration: `e4f8a7b9c0d1`
(`research_sessions`, `research_sources`, `research_claims`; downgrade drops them).
All reads are scoped by `owner_id`; other users get 404.

Limits (disclosed): the analyst sees ~500-character excerpts of up to 60 sources, so
quotes can only come from those excerpts; independence is a registrable-domain
heuristic (no public-suffix list, ownership not checked); `web_read` is not restricted
to search results (see the tool's docstring for the residual exfiltration-by-URL risk);
tool calls are bounded by the existing 3 tool rounds and 5 s per call per agent step;
verified only with scripted LLMs/search and no live provider or search backend; no
Playwright E2E for the new page; nothing was deployed and no live data was touched
(migration applied to the isolated `aiagent_test` database only).
