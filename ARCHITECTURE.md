# AI-Agent-Platform — Architecture

This document describes the system as actually implemented and verified, not an aspirational design. Every claim here has a corresponding passing test or a direct code reference.

## 1. Overview

A production-grade modular monolith implementing an AI chat platform with an intelligence layer: task analysis, agent selection, model routing, tool use, self-review, and multi-agent orchestration — all built on PostgreSQL, Redis, and Celery.

## 2. Technology stack

| Concern | Technology | Why |
|---|---|---|
| Web framework | FastAPI + Pydantic v2 | Async-native, typed request/response validation |
| Database | PostgreSQL 16 + pgvector | Concurrent-write safe, real constraint/index support |
| ORM | SQLAlchemy 2.x (async) | Typed models, async session management |
| Migrations | Alembic | Versioned, reversible schema changes; single head `b1c5d4e6f7a8` |
| Cache/broker | Redis | Rate limiting (atomic Lua token bucket), Celery broker, token revocation blacklist |
| Background jobs | Celery (threads pool) + Celery Beat | I/O-bound LLM calls off the request path, dispatched through a transactional outbox |
| Auth | Argon2id + JWT + opaque refresh tokens | Modern password hashing, short-lived access tokens, rotating refresh tokens |
| LLM provider | OpenRouter (via `LLMClient` Protocol) | Provider-agnostic interface; swapping providers means one new class |

## 3. Directory structure

```
app/
  main.py                    FastAPI app factory, middleware, lifespan
  core/                       config.py (typed settings), logging.py (structured JSON + request-id),
                               exceptions.py (typed error hierarchy), security.py (JWT/password/refresh-token crypto)
  database/                   session.py (pooled engine for API, NullPool for workers), base.py, models.py (registrar)
                               migrations/ (Alembic, 18 revisions, single head a9c1e7d4b2f6)
  domain/
    users/                    User, RefreshToken
    conversations/            Conversation, Message, TaskAnalysis, Execution, ExecutionEvent,
                               ExecutionMetric, Outbox
    workspaces/               Workspace, WorkspaceMember, Project, ProjectMember
    sandbox/                  Sandbox, SandboxEvent
  repositories/                user, conversation, message, refresh_token, task_analysis,
                               execution, execution_event, execution_metrics, outbox,
                               workspace, sandbox
  clients/llm/                 LLMClient Protocol, OpenRouterClient, typed provider exceptions
  agents/                      base_agent, task_analyzer, agent_selector, model_router, registry,
                               reviewer, self_reviewing_executor, multi_agent_orchestrator, context_manager
  tools/                       base (Tool interface), calculator_tool, datetime_tool, registry, executor
  services/                    authentication_service, conversation_service, chat_service, execution_history_service, task_queue (protocol)
  cache/                       redis_client, token_revocation, stream_limiter (per-user SSE concurrency cap)
  api/
    routes/                    auth, conversations, chat, executions (history), workspaces, sandbox, catalog, health, realtime (SSE), metrics
    dependencies/               auth (JWT+revocation+active-user check), rate_limit (Redis token bucket),
                               params (shared bounded id/cursor parameter types)
    middleware/                 request_id, error_handling, body_size_limit (pure-ASGI, streaming), security_headers
  schemas/                     auth, chat, conversations, task_analysis, review, workspaces, sandbox, catalog
  sandbox/                     apparmor-profile, seccomp-profile.json
  workers/                     celery_app (queues + Beat schedule), async_bridge (the Celery↔asyncio boundary),
                               queue (legacy Celery adapter), tasks (outbox poller, chat, sandbox)
tests/                         unit/, integration/, api/, security/  (398 tests)
migration_tests/               static migration-graph/head/schema checks (6 tests; separate conftest)
deploy/                        apparmor.sh + systemd unit for the host-side AppArmor load
requirements.txt              runtime dependency inputs (top-level, human-edited)
requirements-dev.txt          adds test tooling (pytest, pytest-asyncio, pytest-cov)
requirements.lock             full transitive runtime lock with sha256 hashes (what the image installs)
requirements-dev.lock         same pins plus test tooling (CI and the test image install this)
                              regenerate both with scripts/lock_python_deps.sh; checked by
                              scripts/check_python_lock.py
```

## 4. Layering

```
API route → Service → Repository → PostgreSQL
Service   → Outbox row (same transaction as the work item)
Celery Beat → process_outbox → broker → worker
Agent     → LLMClient Protocol → OpenRouterClient
```

Routes and services never publish to Celery directly. They insert a durable
`outbox` row in the same transaction that creates the message, execution,
event, or sandbox, so a broker outage cannot lose accepted work. The Celery
Beat schedule is the only publisher. `app/services/task_queue.py` and
`app/workers/queue.py` remain as a legacy adapter, but no production dispatch
path depends on them any more.

No repository knows about HTTP. No service imports Celery — the outbox
repository is the boundary. This is enforced by convention and verified by
inspection (checked as part of every audit in this project's history), not by
a lint rule.

## 5. Primary data flow

```
POST /api/v1/conversations/{id}/messages
  → JWT auth (+ revocation check, + active-user check)
  → Redis token-bucket rate limit
  → ChatService.send_message:
      1. persist user message
      2. TaskAnalyzer.analyze(content)   [BLOCKS on failure — rolls back, 502]
      3. persist TaskAnalysis
      4. AgentSelector + ModelRouter (or manual override, validated)
      5. persist pending assistant message (selected_agent_id, selected_model)
      6. persist Execution + execution_queued event
      7. insert outbox row (message_id, task_type="chat", request_id)
      8. commit all of the above atomically
  ← 202, pending message

Celery Beat (every OUTBOX_POLL_INTERVAL_SECONDS, default 2s):
  → process_outbox → OutboxRepository.claim_pending
      (row lock, pending → delivering, attempts += 1)
  → publish app.workers.tasks.process_chat_message to the chat queue
  → mark delivered, or return to pending with last_error

Celery worker (process_chat_message):
  → async_bridge.run_async: fresh event loop + NullPool DB session per task
  → load conversation history, truncate to token budget (context_manager)
  → load TaskAnalysis → should_orchestrate()?
      yes → MultiAgentOrchestrator (sequential agents, shared context, synthesis, reviewed)
      no  → SelfReviewingExecutor (BaseAgent + tools, bounded review/correction)
  → MessageRepository.complete_pending / fail_pending (idempotent, status-guarded)
  → ExecutionMetricsRepository.record (latency, retries, model, agent)
```

Sandbox creation follows the same shape: the route validates project access
and the request bounds, persists a `queued` sandbox plus a `sandbox_queued`
event and an outbox row in one transaction, and returns 202. Beat publishes
`process_sandbox` to the `sandbox` queue; only the `sandbox-worker` consumes
it. Delivery is at-least-once; the outbox writer's idempotent insert, the
claim lock, and the worker's status guard keep duplicate delivery harmless.
Invalid or unsupported outbox payloads become terminal (`failed`) and fail
their target, so no user-visible row stays pending forever.

## 6. Database schema (18 revisions, single head `a9c1e7d4b2f6`)

The chain is linear:

```
3cb700e60365 → 7e122bca3557 → 832c372cd152 → 1fb0ff7f4b27 → ea9f6752de2b
→ cfa7980ea15b → 22f4fb538a56 → 0243361a036e → 23050e5a2dcb → 87d7b7836dcd
→ 04bbce1cafd7 → cb7169dfb163 (compatibility no-op) → 8a7b3c2d1e5f
→ b7c41e9a2d63
```

`04bbce1cafd7` owns the `sandboxes`/`sandbox_events` DDL. `cb7169dfb163` is
a documented no-op kept so databases that recorded it still resolve;
`8a7b3c2d1e5f` adds `outbox.sandbox_id`; `b7c41e9a2d63` adds outbox
delivery tracking (`attempts`, `last_error`, `delivered_at`) and the
`(status, created_at)` polling index.

- `users` — id, username (unique index `ix_users_username` — the authoritative duplicate check), password_hash, is_active, created_at
- `refresh_tokens` — id, user_id (FK), token_hash (unique, SHA-256), token_family_id, expires_at, rotated_at, revoked_at
- `workspaces` — id, owner_id (FK), name, description, created_at, updated_at
- `workspace_members` — id, workspace_id (FK), user_id (FK), role (owner/admin/member); unique `(workspace_id, user_id)`
- `projects` — id, workspace_id (FK), owner_id (FK), name, description, created_at, updated_at
- `project_members` — id, project_id (FK), user_id (FK), role (owner/admin/member/viewer); unique `(project_id, user_id)`
- `conversations` — id, user_id (FK), project_id (FK, nullable, `ON DELETE SET NULL`), title (≤255), created_at. Composite index `(user_id, id)` serves keyset-paginated listing (`WHERE user_id=? AND id<? ORDER BY id DESC LIMIT n`) as a backward index scan with no sort; its leading column also covers ownership checks and `ON DELETE CASCADE`. A second index covers `(project_id, created_at)`.
- `messages` — id, conversation_id (FK), role, content, status (pending/completed/failed), error, created_at, updated_at, selected_agent_id, selected_model
- `task_analyses` — id, message_id (FK, unique), task_category, complexity, required_agents (JSONB), required_tools (JSONB), estimated_risk_level, suggested_execution_steps (JSONB)
- `executions` — id (= message_id, FK, one-to-one), conversation_id (FK), user_id (FK), status (pending/running/completed/failed), selected_agent_id, selected_model, started_at, completed_at, created_at, heartbeat_at (worker lease clock), recovery_count (reaper re-queue budget + lease fencing token); partial index `(status, heartbeat_at) WHERE status IN ('pending','running')` for the stale-execution reaper (`app/workers/execution_recovery.py`, revision `a9c1e7d4b2f6`); indexes `(user_id, id)` and `(conversation_id, id)` serve execution history and SSE discovery (revision `c5d2a8f1e39b`)
- `execution_events` — event_id, execution_id (FK), sequence, event_type (`execution_queued`, `agent_selected`, `execution_started`, `execution_contribution`, `tool_started`, `tool_completed`, `tool_failed`, `message_update`, `execution_completed`, `execution_failed`), payload (JSONB), created_at; unique `(execution_id, sequence)`. The durable, ordered progress log of an execution. Writers append through `ExecutionEventRepository.append` (sequence = max + 1 under a row lock on the execution, so sequence order is commit order). Every payload is sanitized on write and again on read by `app/core/event_payload_sanitizer.py` (credential-like keys, prompt-like keys, credential-shaped substrings and configured secrets are redacted; size is bounded). Read through `GET /api/v1/executions`, `GET /api/v1/executions/{id}`, `GET /api/v1/executions/{id}/events?after_sequence=` (owner only, 404 otherwise) and pushed live by the SSE stream, whose event `id` (`<execution_id>:<sequence>` pairs) is the resume cursor accepted back as `Last-Event-ID` or `?cursor=`. PostgreSQL is the only store involved; Redis holds none of this
- `execution_metrics` — id, message_id (FK, unique), status, latency_ms, retry_count, model, agent_id, created_at
- `sandboxes` — id, project_id (FK), user_id (FK), conversation_id (FK, nullable), status (queued/starting/running/completed/failed/timed_out/terminated), runtime (python/node), command, files (JSONB), environment (JSONB), stdout, stderr, exit_code, timestamps, cpu/memory limits, timeout_seconds, max_output_bytes; indexed by `(project_id, created_at)` and `(user_id, created_at)`
- `sandbox_events` — event_id, sandbox_id (FK), sequence, event_type, payload (JSONB), created_at; unique `(sandbox_id, sequence)`
- `outbox` — outbox_id, message_id (FK, nullable), sandbox_id (FK, nullable), task_type, status (pending/delivering/delivered/failed), payload (JSONB), attempts, last_error, created_at, delivered_at. A check constraint enforces exactly one of `message_id`/`sandbox_id`; partial unique indexes prevent duplicate active rows per message/sandbox.

All FKs `ON DELETE CASCADE` except `conversations.project_id` (`SET NULL`)
and `sandboxes.conversation_id` (`SET NULL`). Composite index on
`messages(conversation_id, created_at, id)` for keyset pagination. Partial
index on `messages(updated_at) WHERE status='pending'` for stuck-message
recovery.

## 7. Authentication & security

- Registration: Argon2id password hashing, run on a small dedicated thread pool (`hash_password_async`) so a login/registration burst cannot freeze the event loop; the pool size also caps concurrent 64 MiB hashes. Duplicate usernames are decided by the database's unique index (check-then-insert alone is racy): the repository inserts inside a SAVEPOINT and maps *only* that violation to `UsernameTakenError` → HTTP 409.
- Login: returns a short-lived JWT access token (24h default) **and** a long-lived opaque refresh token (30 days default, SHA-256-hashed at rest).
- Refresh: single-use rotation — each refresh issues a new pair and invalidates the one used. Rotation is an atomic compare-and-set (`UPDATE … WHERE rotated_at IS NULL AND revoked_at IS NULL`), so two concurrent refreshes of one token cannot both succeed. Replaying an already-rotated token — or losing that race — revokes the **entire token family**, and the route commits that revocation even though the request itself returns 401 (otherwise it would be rolled back). Note: access tokens already issued remain valid until they expire or are logged out.
- Logout: immediately revokes the presented access token via a Redis blacklist keyed by JWT `jti`, TTL = remaining token lifetime (self-cleaning).
- Every protected route verifies: valid signature/issuer/algorithm → not revoked → user exists and is active.
- IDOR protection: every conversation/message read goes through an ownership-scoped query (`get_owned`), never fetch-by-id-alone.
- Rate limiting: atomic Redis Lua token bucket, per-IP **and** per-user, on login/register/refresh/chat and conversation creation (`RATE_LIMIT_CONVERSATION_CREATE_PER_MINUTE`, default 30). The per-user bucket is keyed on the user id proven by a validly signed token (never on the raw bearer string); invalid tokens fall back to the per-IP bucket only. Fails open on Redis outage (logged). Behind a reverse proxy the per-IP bucket sees the proxy's address unless uvicorn is configured to trust forwarded headers — see DEPLOYMENT.md.
- Request size: `BodySizeLimitMiddleware` (pure ASGI) enforces `MAX_REQUEST_BODY_BYTES` for declared `Content-Length` *and* for chunked bodies, counting bytes as they stream and cutting the request off (413) before FastAPI/Pydantic buffer it. A malformed `Content-Length` is a 400. Rejections send `Connection: close`.
- Input bounds: every request string field has a `max_length` matching its column or purpose; integer path/query ids are bounded to the PostgreSQL `INTEGER` range (`api/dependencies/params.py`) so out-of-range values are a 422, not a driver error; list endpoints are keyset-paginated with a hard `limit` (`GET /conversations`: default 50, max 100; `GET …/messages`: max 200).
- Resource bounds: SSE streams are capped per user (`MAX_CONCURRENT_STREAMS_PER_USER`, Redis sorted set with self-expiring slots); the worker loads at most `max_context_tokens + 1` messages per task; the calculator tool refuses any expression whose integer operands/results could exceed ~3,900 digits *before* computing them (the executor's timeout cannot interrupt synchronous CPU-bound work).
- Configuration safety: `ENVIRONMENT=production` (case/whitespace-insensitive) refuses to start with the `.env.example` placeholder secret or an `APP_SECRET_KEY` shorter than 32 characters; `JWT_ALGORITHM` is restricted to HS256/HS384/HS512.
- Security headers: `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy` on every response.
- Agent Permission System: each agent declares an explicit tool allowlist (`None` = unrestricted); enforced both at the tool-offer stage and again at execution time (defense-in-depth against a model requesting an unoffered tool).
- Tool execution bounds (`app/tools/executor.py`, `app/agents/base_agent.py`): every tool result is capped at `MAX_TOOL_OUTPUT_CHARS` (16,000) before the model, the idempotency ledger or the event log sees it; a non-string result is a failure, never a success; one model turn may request at most 8 tool calls (the rest are answered "not executed"); a failed call reaches the model labelled as a failure. Each tool start re-checks the execution claim (chat) or the run's status and attempt (workflow and goal runs, including the verification remediation), so no tool starts after a cancel, re-queue or takeover; a workflow worker stopped this way writes nothing to the run. Metrics: `aiagent_tool_calls_total{tool,outcome}`, `aiagent_tool_execution_duration_seconds`, `aiagent_tool_dispatch_duration_seconds`.
- Sandbox creation: requires access to the target project, validates the runtime, file map, environment map and byte budgets, and rejects traversal, NUL bytes, absolute paths and invalid environment-variable names before anything is written to disk. Files are written under a per-sandbox directory at mode `0600` inside a `0700` root. The container command is fixed per runtime; the user supplies the program, not the Docker invocation.

## 8. The AI intelligence layer

- **Task Analyzer**: classifies every user message (category, complexity, risk, suggested steps) before dispatch. **Fails closed** — analysis failure blocks the request entirely (no message reaches background execution on incomplete analysis).
- **Agent Selection**: deterministic category→agent mapping, or an explicit manual override (validated against the registry).
- **Model Router**: deterministic complexity→model mapping, or a manual override (validated against a configured allow-list).
- **Dynamic Tool System**: a real, bounded tool-calling loop (max 3 round-trips) with two functioning tools (safe AST-based calculator, no `eval()`; current UTC datetime).
- **Self-Review**: every response (single-agent or orchestrated) is reviewed by a second LLM call before being returned; one bounded correction attempt on failure; gracefully degrades to the unreviewed draft if the reviewer itself fails.
- **Multi-Agent Orchestration**: activates only for high-complexity tasks whose analysis names ≥2 real registry agents; runs them sequentially with shared context, then synthesizes and reviews the combined answer. Bounded to 3 contributing agents.
- **Context management**: conversation history is truncated to a configurable token budget (character-based estimate, provider-agnostic) before every LLM call — never unbounded.

## 9. Observability

Structured JSON logs, every line correlated with a `request_id` that propagates from the originating HTTP request across the Celery boundary (set into a contextvar in the sync task body before `asyncio.run()`, verified by test). Real-token usage (prompt/completion/total) is logged from every provider response. `execution_metrics` provides queryable aggregation (success rate, average latency, average retries, breakdowns by model/agent) via `GET /api/v1/metrics/summary`.

## 10. Sandboxed execution

Sandbox execution is built, not deferred. The API surface is
`POST /api/v1/sandbox?project_id=`, `GET /api/v1/sandbox/{id}`,
`GET /api/v1/sandbox/{id}/events`, and
`POST /api/v1/sandbox/{id}/terminate`, supporting Python and Node runtimes.

Dispatch follows the same transactional-outbox path as chat: the route
commits the sandbox row, a `sandbox_queued` event and an outbox row together,
Beat publishes `process_sandbox` to the `sandbox` queue, and only the
`sandbox-worker` consumes it. There is no direct `send_task` from the route.

The worker executes the untrusted program in a separate container:

- Non-root uid/gid 1000, `--init`, `--read-only` root filesystem.
- `--cap-drop ALL` and `no-new-privileges:true`.
- `--network none`.
- Seccomp profile argument is mandatory; if the file is absent the worker
  fails closed before invoking Docker.
- AppArmor profile name is passed to Docker; the profile must be loaded on the
  host for the container to start. The worker does not and cannot load it.
- Memory limit with an equal `--memory-swap` (no swap fallback), CPU cap,
  PID limit 64, `core=0:0`, `nofile=1024:1024`.
- A `noexec,nosuid,nodev` tmpfs at `/tmp` for scratch space, owned by uid/gid
  1000 with mode `0700`. It is the only writable path; it lives at `/tmp`
  because the AppArmor profile grants `/tmp/** rw` but `/workspace/** r` only.
- `--log-driver none` and a one-second stop timeout.
- Workspace is bind-mounted **read-only** at `/workspace/src` via `--mount`
  (which fails closed if the source is missing, unlike `-v`, which would
  silently create a root-owned directory on the daemon host).
- The workspace root (`SANDBOX_WORKSPACE_ROOT`) must be an absolute path
  mounted identically on the worker and the Docker host, because the daemon
  resolves bind-mount sources on the host. It must be writable by uid/gid
  1000. The worker creates per-run directories at `0700`, files at `0600`,
  and removes the workspace on success, error, timeout and cancellation.
- Docker API access goes through a pinned, read-only, capability-dropped
  socket proxy on an internal network, with `EXEC` and the volume/network/
  build/auth/swarm surfaces denied.

**Verification boundary:** all of the above is verified as repository
configuration and unit-testable launch arguments. On the development host,
kernel enforcement was additionally verified on 2026-11-14 with a real job
submitted through the API: the profile is loaded in enforce mode and the run
was confined by it (python runtime only; the node runtime is unverified). Any
other host is unverified until that evidence is reproduced there. See
`DEPLOYMENT_GATE.md` §3.

## 11. Platform features (added 2026-11-16)

Everything below follows the existing layering (route → service → repository
→ PostgreSQL), uses the transactional outbox for background work, and is
covered by tests. Full API list: `docs/PLATFORM_FEATURES.md`.

| Area | Summary | Durable store |
|---|---|---|
| RBAC | `users.role` (`user`/`admin`), permission table in `app/core/permissions.py`, `require_permission()` dependency. Role is read from the DB on every request (never from the token). First admin: `python -m app.maintenance.manage_users promote <name>`. | `users` |
| Audit log | Append-only `audit_logs`, written in the caller's transaction (denials/failed logins commit before the error). Details pass the event sanitizer. | `audit_logs` |
| Metrics | `/api/v1/metrics/summary` is scoped to the caller; platform-wide figures need `admin:metrics:read`; Prometheus `GET /metrics` needs `METRICS_TOKEN` (404 when unset). | PostgreSQL (gauges computed at scrape) |
| Models | Catalog with tiers, price, fallbacks; `MODEL_FALLBACKS` chain handled by `FallbackLLMClient`; usage costed per model that actually answered. | `usage_records.metadata.models` |
| Quotas | Monthly tokens/cost, daily messages; platform defaults + per-user override; checked before any work or provider call; HTTP 429 `quota_exceeded`. | `user_quotas`, `usage_records`, `executions` |
| Files | Project files; type decided from content; per-route upload size limit; text extraction in a background job; project-role authorization; blobs behind a `FileStorage` interface (local volume). | `project_files`, `file_data` volume |
| Tools | Argument validation against the tool schema, `ToolContext` (user/project from DB rows), approval gate; tools: calculator, datetime, project_file_search/read, memory_search/save, http_fetch (SSRF-hardened, approval-gated). `register_tool()` is the extension point. | — |
| HITL | Approval-gated tool calls create a `tool_approvals` row + notification and wait (bounded); owner approves/rejects exactly once via API; expiry = rejected. Executions can be cancelled (`cancelled` status, honoured at the next heartbeat). | `tool_approvals`, `executions` |
| Memory & knowledge graph | One `memories` store (pgvector HNSW + full-text) with scopes (user/project/workspace/agent), tiers (short-term/long-term/episodic/semantic), certainty (stated/inferred/uncertain), versions, provenance, contradiction flags and retention; a relational knowledge graph (`kg_entities`, `kg_relations`, `kg_evidence`, `memory_entity_links`) in the same PostgreSQL. Retrieval fuses semantic, lexical and graph hits, reranks by freshness/confidence/certainty, then removes the weak tail, near-duplicates and the less trustworthy side of contradictions (`app/memory/selection.py`); recall re-checks current project/workspace access. Evaluation: `docs/MEMORY_RETRIEVAL_EVALUATION.md`. Background jobs `memory_ingest` / `memory_consolidate`. See `docs/PLATFORM_FEATURES.md` (Phase 5). | `memories`, `memory_versions`, `memory_sources`, `memory_conflicts`, `memory_settings`, `kg_*`, `memory_entity_links` |
| Agents | Custom agents (prompt + tool allow-list), moderated marketplace (public + approved), installs; editing a published agent returns it to review. IDs: `custom:<id>`. | `custom_agents`, `agent_installs` |
| Workflows | DAG of agent steps (`{{input}}`, `{{steps.<id>.output}}`), parallel branches, fail-fast, schedule (`next_run_at`, Beat tick), run snapshots the definition. | `workflows`, `workflow_runs` |
| Evaluations | Suites of cases scored by content checks and an optional LLM judge; runs are comparable; leaderboard = best run per agent+model. | `evaluation_suites`, `evaluation_runs` |
| Notifications | Durable rows + list/unread/read API + SSE stream with resume cursor. | `notifications` |
| Background jobs | `background_jobs` + `outbox.job_id`; claim/heartbeat/deadline/cancel/stale-reaper in `app/workers/jobs.py`; handlers: `file_process`, `workflow_run`, `evaluation_run`. Jobs are never auto-retried (they spend budget). | `background_jobs` |

**Durable vs ephemeral.** PostgreSQL holds everything above. Redis holds only
rate-limit buckets, the token blacklist, SSE slot counters and the Celery
broker; losing it loses no data (outbox rows are re-published).

**Migrations** (head `b1c5d4e6f7a8`, 24 revisions): `d7e1f0a2b3c4` roles/audit/
quotas/notifications; `e8f2a1b3c4d5` jobs/files/approvals/cancellation;
`f9a3b2c4d5e6` pgvector memory; `a7c1d9e2b4f6` memory v2 + knowledge graph (Phase 5); `a0b4c3d5e6f7` agents/workflows/evaluations; `b1c5d4e6f7a8` approvals for workflow runs.

## 12. Known limitations

- Embeddings need an OpenAI-compatible endpoint; without one memory is
  keyword-only. `memories.embedding` is fixed at 1536 dimensions.
- File storage is a single local volume; an object-store `FileStorage`
  implementation is the path to multi-host API replicas.
- Workflow and evaluation runs are not auto-retried and cannot resume
  mid-run after a worker crash (the run is failed by the stale-job reaper).
- Tools needing approval are denied inside workflows/evaluations (no human
  is present).
- Pre-existing, unchanged: the sandbox C4 closure limits in
  `C4_PRODUCTION_READINESS_REPORT.md` still apply (development host only;
  Node runtime process-level confinement not inspected).
- Tenant-level isolation/billing is not built; workspaces and projects are
  the sharing boundary.
