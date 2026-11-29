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

### Planning and goal execution reliability

No migration (all state is in existing JSONB columns of `workflow_runs` and in
`tool_approvals`). Applies to goal runs and stored workflow runs alike.

* **Crash recovery under a new token**: a job that finds its run still `running`
  (its previous worker was reaped) takes the run over in one guarded update that
  bumps `attempt` and moves the job payload to the new value. A slow-but-alive
  previous worker is fenced out of every write. The generic job runner no longer
  runs `on_failure` for an attempt whose lease was taken by a newer claim (before,
  such a worker cancelled the run under its successor).
* **Interrupted steps**: a step recorded `running` at recovery re-runs and gets
  `recoveries` (its side-effecting tool calls are deduplicated by the
  idempotency ledger, see "Durable tool-level idempotency" below); after `WORKFLOW_STEP_MAX_RECOVERIES`
  interruptions it is failed with that reason instead of re-run. Completed steps
  are never re-run (resume, retry, recovery, approval).
* **Graph check at execution**: a stored definition is re-checked for unknown
  dependencies and cycles before it runs (`plan_invalid`), using the same
  `dependency_graph_error` as request validation.
* **Per-step human approval**: a step with `requires_approval: true` parks the run
  (`paused`, `config.awaiting_approval`, `config.step_approvals`) once nothing
  else can run; the request is a `tool_approvals` row (`tool_id='workflow.step'`,
  expiry `WORKFLOW_STEP_APPROVAL_TTL_SECONDS`). `POST /approvals/{id}/approve|reject`
  (owner only, single-use) re-queues the run when every awaited step is decided;
  approved steps run, rejected ones fail (or are carried past with
  `on_error: continue`) and a retry asks again. `POST .../resume` is refused while
  an awaited approval is pending; after it expired, resume asks again.
* **Partial results**: a run whose failed steps were carried past completes with
  `partial: true` and a `partial_completion` decision; failed branches are not
  merged; if no final step produced output the run fails. Skipped steps carry
  `skip_reason` (`upstream step 'x' failed` / `run stopped ...`).
* **History**: `decisions` is now kept for every run and adds `recovered`,
  `checkpoint` (per wave), `step_retry`, `cancelled`, `job_ended`,
  `step_awaiting_approval`, `step_decided`, `step_approved`, `step_rejected`,
  `partial_completion`, `plan_invalid`. Cancel and job failure close the step
  record (`cancelled` / `interrupted` instead of a stale `running`). This log lives
  on the run row; chat execution events (and their retention/archive) are a
  separate system and do not touch it.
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


### Durable tool-level idempotency

Migration `d4e6f8a0b2c3` (table `tool_operations`). Code: `app/tools/idempotency.py`
(ledger), `app/tools/executor.py` (integration point),
`app/repositories/tool_operation_repository.py`, `app/api/routes/tool_operations.py`.

* **What is recorded**: every call of a tool whose `side_effect_for()` is not
  `none`, made in a goal/workflow run step or a chat execution. Classification:
  `repeatable` -- `memory_save`, `code_write_file`, `code_run`, browser batches that
  need no approval; `external` -- `code_edit_file`, `integration_run_tool`,
  `integration_call` with POST/PUT/PATCH/DELETE, browser batches that need approval.
  Read-only tools (search, read, calculator, `http_fetch`, `integration_call` GET)
  never touch the ledger. Evaluations carry no ledger.
* **Key**: `sha256(v1 | user | run or execution | step | tool | sha256(canonical
  args) | ordinal)`; the ordinal counts identical calls within one pass of a step,
  and a provider retry or provider-failure re-delegation of the step restarts the
  pass. Never random. The scope's fencing token (`run.attempt` /
  `execution.recovery_count`) is stored as `attempt`; an older attempt cannot act
  on a row a newer one claimed.
* **Lifecycle**: `pending` (intent committed) -> `executing` (committed just before
  the call) -> `completed` (result sealed with an app-key-derived key, purpose
  `tool-operation-result`) / `failed` (definite tool failure; may run again) /
  `uncertain`. The approval gate runs only for calls that will execute; a replay
  asks no approval because nothing runs.
* **On a later dispatch of the same key**: completed -> stored result returned,
  tool not called; failed/pending -> runs again; executing within the call's
  timeout + 5 s -> waits for it (concurrent duplicate or slow predecessor);
  executing past that -> `repeatable` runs again, a call with a provider key is
  re-sent with the same key, otherwise `Tool.reconcile()` checks the recorded
  reference (browser action id, sandbox id) or target state (file contents for
  `code_edit_file`); if it cannot tell, the row becomes `uncertain`.
* **Uncertain** operations are never executed again automatically. The agent is
  told the outcome is unknown, the run records an `operation_uncertain` decision
  (and the step `uncertain_operations`), and the owner settles it with
  `POST /api/v1/tool-operations/{id}/resolve` `{"outcome": "completed"|"not_executed"}`
  (owner only, 404 for others, 409 unless uncertain, audited as
  `tool_operation.resolved`). `GET /api/v1/tool-operations?status=&workflow_run_id=&execution_id=`
  lists the owner's records (redacted argument summary, never the stored result).
  Both routes require an interactive login (not on the API-key surface).
* **Ambiguous failures**: a tool raises `ToolOutcomeUncertain` when it cannot know
  whether its effect happened. `integration_call` does so for a write that was sent
  but got no answer (`ConnectorHttpError.sent`); a timeout, cancellation or
  unexpected error of an `external` call is also recorded as uncertain.
* **Provider-native idempotency**: an integration manifest may declare
  `idempotency_header` (e.g. `Idempotency-Key`; reserved and auth headers are
  refused). Agent writes then carry the operation key in that header, and an
  interrupted write is re-sent with it instead of being held uncertain.
* **Lost result write**: if the effect happened but the result cannot be written
  (three tries), the agent still gets the real result, the row stays `executing`,
  and the next dispatch reconciles or marks it uncertain -- never "failed".
* Frontend: goal run view shows `operations_replayed` / `operation_uncertain`
  decisions and per-step counts.

#### Uncertain-operation reconciliation and owner resolution

Migration `e5f7a9b1c3d4` (table `tool_operation_decisions`; `tool_operations`
gains `arguments_sealed`, `uncertain_at`, `notified_tries`). Code:
`app/services/tool_operation_service.py`, `app/api/routes/tool_operations.py`.

* `GET /api/v1/tool-operations/{id}`: the operation with its recorded
  `reference`, redacted argument `summary`, uncertainty reason (`error`),
  `uncertain_at`, `reconcilable`, `resolution_kind` and the full decision history.
* `POST /api/v1/tool-operations/{id}/reconcile`: **verification**. The tool's
  own `reconcile()` asks the external system what happened, using the original
  arguments (kept sealed under purpose `tool-operation-arguments`, never returned)
  and the reference the call recorded. It never re-executes the call and is
  bounded by `TOOL_OPERATION_RECONCILE_TIMEOUT_SECONDS` (default 15). Outcome
  established -> settled with `resolution_kind = "verified"`; otherwise an
  `unresolved` decision with the reason is recorded and it stays `uncertain`.
* `POST /api/v1/tool-operations/{id}/resolve` `{"outcome": "confirmed_applied" |
  "confirmed_not_applied" | "unresolved", "note"?}`: **the owner's assertion**.
  The first two settle it with `resolution_kind = "owner_confirmed"` (never shown
  as verified); `unresolved` records that the owner cannot tell yet, and it stays
  uncertain and unrepeated. `completed` / `not_executed` remain accepted aliases.
* Semantics: owner only (404 for anyone else), interactive login only, rate
  limited. Settling is a compare-and-set on (status `uncertain`, `tries` = the
  episode seen); a partial unique index allows one final decision per episode, so
  concurrent or conflicting requests produce exactly one winner and 409s. An
  `Idempotency-Key` header makes a retried request return the first answer
  (stored durably with the decision; reused for a different decision -> 409).
  Every new decision is audited (`tool_operation.resolved` /
  `tool_operation.reconciled`) in the same transaction. A final decision is
  irreversible; there is no correction workflow. "Not applied" lets a re-run
  perform the action; if that is interrupted too, it is a new episode.
* Automatic reconciliation during a re-dispatch is also recorded as a verified
  decision (`evidence.trigger = "automatic"`).
* Notifications: when an operation becomes uncertain the owner gets one
  `tool_operation.uncertain` notification (severity warning) per episode,
  claimed by a compare-and-set on `notified_tries`, so duplicate events do not
  duplicate it. It goes through `SmartNotifier` (mute, minimum severity, quiet
  hours, hourly cap, email channel) and doubles as a webhook event type.
* Reconciliation paths: browser batches (the browser worker's own action row),
  `code_edit_file` (file state), `integration_run_tool` (sandbox), and
  `integration_call` writes when the manifest declares `operation_lookup_path`
  (docs/MARKETPLACE.md). Others can only be resolved by the owner.
* UI: `/operations` ("Uncertain actions"): uncertain and settled actions, tool,
  run/execution, times, reason, evidence and history; owner actions with an
  explicit irreversibility confirmation. Notifications and the goal-run view link
  to it (`/operations#op-<id>`).
* SDKs: Python `ManagementClient.list_tool_operations / get_tool_operation /
  resolve_tool_operation / reconcile_tool_operation`; TypeScript
  `ManagementClient.toolOperations.list / get / resolve / reconcile`. Both use an
  interactive login, not an API key.

Limits: a verified outcome is only as reliable as the external system's answer
(e.g. a lookup endpoint's 404 is trusted to mean "never applied", as its manifest
declares). Operations recorded before `e5f7a9b1c3d4` have no sealed arguments and
can only be resolved by the owner. Exactly-once is still not guaranteed.

Limits: exactly-once is NOT guaranteed for arbitrary external systems. Without
provider idempotency or a reconciliation path, an interrupted external call is
at-most-once (held as uncertain, not repeated); a model that chooses different
arguments on the re-run produces a different operation; `repeatable` calls may run
twice after an interruption (by definition harmless). Results are capped at
100 000 characters.
Results are sealed under `APP_SECRET_KEY`'s rotation ring and re-encrypted by
`python -m app.maintenance.rotate_secrets --apply` (target `tool_operations`); a
result sealed under a key that has left the ring is unreadable (the replay then
says so and still does not re-run the call). Records are kept for the life of
their run / execution (deleted with it by FK cascade); there is no separate
retention job.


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

## AI Coding Environment (Phase 4)

A code workspace built on the existing goal runs, sandbox, jobs/outbox, memory,
projects, audit and notifications -- no parallel systems. All routes are
`/api/v1/code/...`, owner-scoped (another user's ids answer 404).

1. **Repositories.** `POST /code/connections` stores a GitHub/GitLab personal access
   token (verified against the provider, Fernet-encrypted with
   `CODE_TOKEN_ENCRYPTION_KEY` or a key derived from `APP_SECRET_KEY`; never returned,
   only the last 4 characters). `POST /code/projects` connects an https repository on an
   allow-listed host (`CODE_GIT_HOSTS`) to a platform project the caller can write to and
   enqueues the `code_clone` job, which chains `code_index`. Git runs as a hardened
   subprocess (no shell, scrubbed env, https only, no redirects, hooks/fsmonitor/filters
   off, timeouts, bounded output; the token travels only as an env-supplied
   Authorization header). Main checkout + one `git worktree` per task under
   `CODE_WORKSPACE_ROOT` (a new `code_data` volume shared by `api` and `worker`).
2. **Code intelligence** (`app/code/parsing.py`, `indexer.py`). Files, symbols
   (classes/functions/methods), import graph (resolved to repository files) and call
   references; text chunks with GIN full-text and best-effort pgvector embeddings
   (`CODE_MAX_EMBEDDED_CHUNKS`; without the embedding provider search is text-only).
   Python is parsed exactly (`ast`); JavaScript/TypeScript with conservative line
   patterns. `GET /code/projects/{id}/search|symbols|trace|dependencies`; a deterministic
   architecture summary is stored on the project and saved to project memory.
   Credential-style files (`.env`, keys, ...) are never indexed, read, written or sent to
   a model. Caller tracing is **name-based and approximate** (the API says so).
3. **Coding tasks** (`POST /code/tasks`): a branch `ai/<slug>-<id>` in its own worktree
   plus, optionally, a goal run (`mode: "coding"`) with a deterministic plan --
   `code_architect_agent` (read-only) -> `code_engineer_agent` (edits + focused checks) ->
   `code_tester_agent` -- so plan approval/editing, budgets, critic review, pause/resume/
   retry/cancel are the goal-run endpoints. Task kinds: change, bugfix, refactor,
   optimize, document, explain (read-only). Agents use `code_*` tools scoped by the run's
   own `code_task_id`; the model supplies only repository-relative paths.
4. **Execution.** `POST /code/tasks/{id}/run` and the `code_run` tool snapshot the
   worktree into an ordinary sandbox run (offline, non-root, AppArmor/seccomp as
   documented in C4). Only closed profiles exist: `python_unittest`, `python_compile`,
   `python_script`, `node_script`, `node_syntax` -- parameters are validated and embedded
   as JSON, never concatenated; there is no shell, network, pip or npm.
5. **Git operations.** Diff (`GET .../diff`), commit (`POST .../commit`, generic
   platform identity, never the user's email), rollback of uncommitted work or to an
   earlier commit of the task branch, discard (removes worktree + branch). Manual edits,
   commits and rollbacks are refused while the agents' run is `running`.
6. **Review and approval.** `POST .../review` = static rules (secrets, eval/shell/pickle/
   TLS-off/SQL-format patterns, syntax, deleted/shrunk/skipped tests, sensitive paths) +
   conflicts with other open tasks (+ optional upstream merge-conflict check) + optional
   base-vs-change test run in the sandbox (pass->fail = regression) + the independent
   `CodeReviewer` agent (separate prompt, no tools, no authors' reasoning; own model via
   `CODE_REVIEW_MODEL`). A successful agent run is reviewed automatically. Reviews are
   bound to the diff hash. Committing with blocking or sensitive findings needs an explicit
   acknowledgement; `POST .../approve` needs a clean tree, HEAD == the approved commit, a
   review of the *current* diff, and explicit acknowledgement of critical/high findings and
   sensitive paths. Any later edit/commit/rollback clears the approval. `POST
   .../pull-request` prepares title/body; `POST .../publish` pushes the branch (never
   forced, only `ai/...`) and opens a **draft** PR/MR -- the only step that leaves the
   platform, and agents hold no tool for it.
7. **Persistent context.** Architecture and each run's outcome become project memory
   (existing `remember_outcome`); an interrupted task resumes through the run's
   resume/retry (worktree and branch persist; the task returns to `running`).
8. **Frontend** `/code` (Coding Workspace): accounts, repository connection, repository
   browser/editor (read-only main checkout, editable task worktree), code-intelligence
   lookups, task creation, live agent activity (shared goal-run view), diff viewer,
   commit/rollback, terminal output, review results and the approve -> PR -> publish flow.

Config: `CODE_*` in `.env.example`. Tables/migration `f5a9c3d7e1b2` (nine tables; downgrade
drops them -- repositories themselves are not touched). Docker: `git` added to the runtime
image and a `code_data` volume mounted on `api` and `worker` (compose edited; not deployed).

Limits (disclosed): verified against a local bare repository with a scripted model and
scripted provider REST/push calls -- no real GitHub/GitLab, no live model, and the sandbox
containers themselves were not started in these tests (run submission, snapshot contents and
the generated runner code are verified; the runner's unittest code was executed locally
with python3); the sandbox is offline with stock python/node images, so pytest/npm-based
suites cannot run there; `include_tests` (base-vs-change test run) only covers `python_unittest` and has **no automated test** because it needs the sandbox worker; embeddings were
not exercised with a real provider; JS/TS parsing is heuristic (no Go/Java/Rust symbols);
call tracing is name-based; per-task review cost is not yet recorded in usage records
beyond the run's token total; multi-user access to one code project is not supported
(owner only); nothing was deployed, the image/compose changes were not built, and the
migration was applied to the isolated `aiagent_test` database only. Hosts other than
github.com/gitlab.com (self-hosted GitLab) are supported via `CODE_GIT_HOSTS` but untested.

## Advanced Memory & Knowledge Graph (Phase 5)

One memory implementation: the existing `memories` table and `MemoryService` were extended, not
duplicated. Everything is PostgreSQL (pgvector + full-text + relational graph tables); no new
datastore, because nothing measured requires one.

1. **Unified memory.** Every memory has a *scope* -- `user` (everywhere), `project`, `workspace`
   (all projects of one workspace) or `agent` (only that agent, optionally within a project) --
   a *tier* (`short_term` expires after `MEMORY_SHORT_TERM_TTL_HOURS`, `episodic`, `long_term`,
   `semantic`), a *kind* (fact, preference, note, summary, decision, episode), a *certainty*
   (`stated`/`inferred`/`uncertain`) and a confidence. Scope targets are validated against the
   caller's project/workspace membership; recall in a context only sees memories whose scope
   matches it (`MemoryRepository._visible`), always owner-only. Context persists across
   conversations, devices (it is server-side) and background tasks (goal runs, research, code).
2. **Knowledge graph.** `kg_entities` (person, organization, project, concept, document,
   decision, repository, technology, event, other), `kg_relations` (typed, directed),
   `kg_evidence` (provenance of each entity/relation: conversation, goal run, research
   session + source URL + quote, repository, file, or "added by you") and
   `memory_entity_links`. Entities dedupe by (user, project scope, type, normalised name).
   A relation may only join entities of the same project or a user-wide one, so a traversal in
   project A never reaches project B. Traversal (`GET /api/v1/knowledge/graph`) and shortest
   path (`/path`) are breadth-first and bounded by `GRAPH_MAX_DEPTH` / `GRAPH_MAX_NODES`.
3. **Retrieval.** `MemoryService.search` fuses semantic (cosine, distance-capped), lexical
   (tsquery built only from word tokens) and graph hits (memories linked to entities named in
   the query -- hop 0 -- or one relationship away -- hop 1) with reciprocal-rank fusion, then
   reranks by freshness (tier half-life; preferences/decisions never age), confidence and
   certainty. Each hit reports `matched_by`, `relevance`, `freshness`, `graph_hops`. Exact
   duplicates are rejected per scope; agent-written near-duplicates (embedding distance <=
   `MEMORY_DEDUPE_DISTANCE` **and** >= 0.9 lexical overlap with the same polarity and numbers)
   become extra provenance on the original. Contradictions (same subject, opposite polarity or
   different numbers) are flagged in `memory_conflicts` -- detection only.
   *Retrieval quality (2026-11-29):* function words never reach the lexical query
   (`QUERY_STOPWORDS`) and words of 5+ characters match as prefixes (`deploy` -> `deploys`).
   After fusion, `app/memory/selection.py` drops hits below 30 % of the best score, skips
   near-duplicates of a better hit, and passes on only the more trustworthy memory of a
   contradicting pair (stated > inferred, then confidence, then newer; recorded open conflicts
   and live polarity contradictions; a number-only difference needs >= 0.75 overlap; a
   *dismissed* conflict keeps both). Stored data is never changed by recall. The recall context
   is re-checked against the user's **current** access (`MemoryService.recall_context_for`):
   after removal from a project, its project memories stop being recalled there; after losing
   workspace or organization access, so do that workspace's memories (fail closed to
   user-wide). Saves of one user are serialised with a transaction-scoped advisory lock (no
   duplicate rows from concurrent identical saves), edits row-lock the memory (each concurrent
   edit keeps its own version), agent-written memory text passes the server-side sensitive-data
   redactor (`app/extension/redaction.py`; what the user types explicitly is kept as typed), and
   recalled text cannot open or close the prompt's `<memory>` / `<related_projects>` blocks.
   Measured before/after: `docs/MEMORY_RETRIEVAL_EVALUATION.md`.
4. **Memory intelligence.** `memory_ingest` jobs learn from finished work: a completed goal run
   (queued automatically on completion, in the completion transaction), a research session
   (verified claims -> `stated` facts, single-source -> `inferred` notes, contradicted/outdated/
   unsupported claims are *not* remembered; each keeps its source URL and quote), a conversation,
   a processed file, or a repository (deterministic: repository + project entities). Model output
   is untrusted: strict JSON parse, bounded fields, and an epistemic guard -- an `uncertain` claim
   can never become a `fact`, and only the user (`POST /memories/{id}/confirm` or an edit) can raise
   certainty. Every edit snapshots the previous state (`memory_versions`, last
   `MEMORY_VERSIONS_KEPT`), restore creates a new version, and resolving a conflict *supersedes* the
   loser (kept as history, provenance and entity links moved to the winner).
   `memory_consolidate` archives expired/over-retention memories, merges duplicates, re-embeds
   memories saved while the embedding provider was down, and flags contradictions. Both jobs are
   idempotent and not auto-retried.
5. **User control.** `GET/PATCH/DELETE /api/v1/memories[/{id}]`, `POST /search`, `/confirm`,
   `/archive`, `/restore`, `PUT /{id}/scope`, `GET /export` (everything, with history, sources and
   graph), `DELETE ?confirm=true[&include_graph=false]`, `GET/PUT /settings` (master switch,
   auto-extract, short-term TTL, episodic retention -- retention archives, never deletes). All audit-
   logged where sensitive (confirm, scope change, conflict resolution, export, settings, delete-all).
6. **Agent integration.** `memory_search` (now scope/agent aware, labels *unverified* and *prior
   work*), `memory_save` (scope, certainty, kind `decision`; provenance = the conversation) and the
   new read-only `knowledge_query` (entity + relationships up to 2 hops) -- granted to every agent that
   already had `memory_search`. Goal runs share *approved* project knowledge with all steps (nothing
   `uncertain`); a finished run's outcome is saved as an `episodic` summary so later runs can reuse
   instead of repeat it. The tool context carries the executing agent's id for agent-scoped memory.
7. **Frontend** `/memory` ("Memory & Knowledge"): Library (search with match explanation, filters,
   create, inspector with edit/confirm/archive/scope/versions/sources/linked entities/conflicts),
   interactive Knowledge graph (SVG force layout, keyboard-accessible nodes and a list view,
   neighbourhood/depth, type filter, path finder, entity inspector with sources, relationships, linked
   memories, add/remove relations), Review (contradictions, possibly-outdated), Privacy & data
   (switches, retention, learn-from, consolidate, export, delete).

Config: `MEMORY_*`, `GRAPH_*`, `MAX_ENTITIES_PER_USER`, `MAX_RELATIONS_PER_USER` (see `.env.example`).
Migration `a7c1d9e2b4f6` (additive columns with constant defaults + eight new tables; downgrade drops
history, provenance, conflicts and the graph and converts `decision`/`episode` kinds to `note`).

Limits (disclosed): verified only against the isolated `aiagent_test` database with scripted
embeddings and a scripted extraction model -- no live provider, nothing deployed, live data untouched;
contradiction detection is lexical (polarity and numbers), so paraphrased contradictions are missed
and some benign pairs are flagged (the user decides); near-duplicate merging is deliberately
conservative; memories are strictly per-user -- no cross-user or cross-member sharing, "workspace"
scope is the owner's own memories across that workspace's projects; entity matching in queries is by
exact name or phrase (no entity embeddings); the graph UI is a client-side layout of at most 100
entities; automatic ingestion covers goal runs/research (conversations, files and repositories are
learned on request or, for repositories, after indexing); `memory_ingest` for a goal run extracts with
the low-complexity model and spends provider budget not yet itemised in usage records.

## Advanced autonomy (Phase 16)

Extends the goal-run engine; nothing here is a second engine. All execution
still goes through goal runs (planner → delegated steps → critics) and their
existing tool, approval and sandbox paths.

| Capability | Where | Notes |
|---|---|---|
| Per-model circuit breaking, health, graceful degradation | `app/clients/llm/model_health.py`, `fallback_client.py` | A model whose circuit is open is skipped without a call; all open → `ProviderCircuitOpenError` (transient). State is per process and ephemeral. Skips are recorded as `model_fallback` decisions (max 20/run). |
| Adaptive model routing | `app/agents/adaptive_router.py` | Chooses only among the operator's permitted models (task type, measured review pass rate, latency EWMA, `MODEL_PRICING`, availability). Single model ⇒ no-op. Recorded as `routing` decisions. Goal runs only. |
| Context engineering | `app/agents/context_assembler.py` | Each step's memory + upstream outputs are fitted to `GOAL_STEP_CONTEXT_MAX_TOKENS` by deterministic extractive compression (no extra model call); recorded as `context_compressed`. |
| Evidence-based verification | `app/agents/verifier.py`, `workflow_run.py` | The critic model turns the goal into requirements; the platform checks cited evidence (quote present in output / tool recorded as successful). Unmet ⇒ ≤ `GOAL_VERIFICATION_MAX_ROUNDS` remediation by the general agent, then the run **fails** with an explicit report (draft kept). Unusable verdict ⇒ recorded as `skipped`, never as passed. Per-run opt-out: `verify_output: false`. |
| Bounded revision / re-delegation | `workflow_run.py` | After a step's review revisions are exhausted it is re-delegated once to `GOAL_FALLBACK_AGENT_ID` with the reviewer's feedback and a fresh bounded revision allowance. |
| Cross-project knowledge | `app/services/cross_project_memory_service.py`, `POST /api/v1/autonomy/knowledge/search` | The caller's own project-scoped memories of *other* projects they are still a member of **and** may work in under the org gate (`ensure_can_chat`). Relevance floor, bounded, provenance (project, certainty, sources). Injected into goal runs as delimited reference data. |
| Autonomous projects | `app/services/autonomy_service.py`, table `autonomous_projects` (migration `a16b2c4d6e8f`), `/api/v1/autonomy/projects*` | Milestone DAG; each milestone is a goal run. Durable state + checkpoints in PostgreSQL. `advance` is idempotent, row-locked, invoked on run completion and by Beat every `AUTONOMY_RECONCILE_INTERVAL_SECONDS`. Failed run ⇒ in-place retry (completed steps kept) up to `AUTONOMY_MAX_MILESTONE_ATTEMPTS`, except runs that stopped on their own budget/deadline; then the project is `blocked` and the owner retries/skips/cancels. Project token/cost budget is carved into per-run budgets (running milestones' unspent reservations count). Approval-gated milestones, pause/resume/cancel, budget change while paused. |
| Performance evaluation | `app/services/agent_performance_service.py`, `GET /api/v1/autonomy/performance` | Measured from the caller's real goal runs (completion, review pass rate, revisions, reliability, latency, tokens, run cost/duration, failure causes). Last 200 runs in the window. |
| Proactive assistance | `app/services/project_assistant_service.py`, `GET /api/v1/autonomy/insights` | Deterministic detectors (failed/parked runs, pending approvals, unmet verified requirements, blocked/paused projects, budget risk, memory conflicts); no model call. Project scope requires membership + org gate. |
| Control center | `frontend/src/app/control-center` | Projects, attention, activity/evidence/reviews, performance. |

Durable vs. ephemeral: project/milestone state, checkpoints, run decisions and
step results are durable (PostgreSQL). Model health/circuit state is
per-process and rebuilt from traffic; Redis holds nothing of record.

Known limits: model health is not shared between processes; cross-project
retrieval covers project-scoped memories only; milestone plans are
user-authored (each milestone's own run is planned by the planner).

## Browser extension and agent integrations (Phase 17)

Chrome/Firefox extension (`extension/`), pairing/connection API (`app/api/routes/extension.py`, migration `b17e3a5c7d9f`) and agent tools for installed marketplace integrations (`app/tools/integration_tools.py`). See [BROWSER_EXTENSION.md](BROWSER_EXTENSION.md).

## Product completion (Phase 18)

**Async Python SDK.** `aiagent_platform.AsyncClient` mirrors `Client` (same resources, retry rules and SSE parsing) on `httpx.AsyncClient`; see `sdks/python/README.md`.

**Email notifications.** An opt-in channel on the existing notification preferences (migration `c18a2e4f6b8d`). Mail is sent only to an address the user has verified with a 6-digit code (`POST /api/v1/proactive/notification-preferences/email`, then `.../email/verify`; `DELETE .../email` removes it). Codes are HMAC-hashed, expire after 15 minutes, can be re-requested once a minute and allow 5 attempts. Email is sent only for notifications that already passed the preference gate (mutes, minimum severity, quiet hours, hourly cap) and are at or above `email_min_severity`, after the transaction commits, via `app/services/email_service.py`. It stays disabled unless SMTP is configured:

| Variable | Meaning |
|---|---|
| `SMTP_HOST`, `SMTP_FROM_ADDRESS` | Both required to enable email |
| `SMTP_PORT` (587), `SMTP_SECURITY` (`starttls`/`ssl`/`none`) | Transport |
| `SMTP_USERNAME`, `SMTP_PASSWORD_FILE` | Optional auth; password read from a file |
| `SMTP_TIMEOUT_SECONDS` (15) | Per-send timeout |
| `PUBLIC_APP_URL` | Absolute web-app URL for links in emails (empty = no link) |
