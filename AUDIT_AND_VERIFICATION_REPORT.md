# AI-Agent-Platform — Final Audit & Verification Report

Audit cycle: F8 / F9 / F10 plus the follow-on full security and resource-exhaustion audit.
Report date: 2026-10-03. This file is part of the archive it describes.

> **How to read this report.** Every claim below is placed in exactly one of three classes —
> **(A) verified by real execution**, **(B) statically inspected only**, or **(C) not verified**.
> Nothing in class B or C is claimed as tested. In particular, **Docker was never executed**
> (it is not installed in the environment that produced this package).

---

## 0. Archive identity

| Item | Value |
|---|---|
| Contents | Complete project, 155 files (154 project files + this report) |
| Top-level directory | `AI-Agent-Platform/` |
| Excluded on purpose | `.git`, `.venv`, `.env` (and every `.env.*` except `.env.example`), `__pycache__`/`*.pyc`, `.pytest_cache`, `.idea/` (IDE config from the original upload), logs, databases, editor/OS/backup files, other archives |
| Archive SHA-256 | **Not embeddable** — a file cannot contain the hash of the archive that contains it. The SHA-256 of the `.tar.gz` is given in the delivery message. The SHA-256 of every file *inside* the archive (other than this report) is in Appendix A. |
| Verification of the archive itself | Extraction and a full test run on the *extracted* copy are performed after creation and reported in the delivery message (they cannot be recorded in a file inside the archive). |

`.git` is not part of the package, and the original upload also had none. The change list in §4 is therefore
computed against the original uploaded archive as the baseline, not against git history.

## 1. Provenance — who changed what

Two kinds of change exist in this tree and the distinction matters:

* **Written and verified in this engagement:** F9, F10 (+ title bound), refresh-token atomic rotation and persisted
  revocation (A), per-user rate-limit key (B), calculator bounds (C), conversation-creation rate limit (H), docs/count updates.
* **Already present in the workspace when work resumed** (not authored by the reviewer; the F8 fix was present before
  the F10 work began, the rest appeared between sessions): F8, D, E, F, G, I. Each was **reviewed line by line against the
  original upload, regression-tested, and kept without modification** — see §3 for how each was checked.

## 2. Final architecture summary

Production-grade modular monolith, strict layering **API → Service → Repository → DB**:

* **API** (`app/api`): FastAPI routes, request-ID / security-header / pure-ASGI body-size middleware, auth + rate-limit +
  bounded-parameter dependencies, centralized error handling (no stack traces to clients).
* **Services** (`app/services`): authentication, conversations, chat (analysis → agent/model selection → queue).
* **Repositories** (`app/repositories`): all SQL; every list read is `LIMIT`-bounded in SQL.
* **Database**: PostgreSQL 16, SQLAlchemy 2 async, Alembic (8 linear migrations, single head).
* **Async work**: Celery (threads pool) over Redis; tool-calling agent loop with permission checks and bounded iterations.
* **Redis**: token-bucket rate limiter, JWT revocation list, per-user SSE stream cap (Lua, atomic). Fails open if Redis is down.
* **Providers**: `LLMClient` abstraction with OpenRouter adapter (timeouts, sanitized errors).
* **Config**: typed settings; production refuses weak/placeholder `APP_SECRET_KEY`.

See `ARCHITECTURE.md` and `DEPLOYMENT.md` for detail.

## 3. Audit items addressed

| ID | Defect (evidence) | Fix | Tests (file) |
|---|---|---|---|
| F8 | Concurrent same-username registration → HTTP 500 (old code: `unhandled_exception` for each losing request) | Unique index is authoritative; repository inserts in a SAVEPOINT, maps only that violation to `UsernameTakenError` → 409 | `test_user_repository`, `test_registration_conflict`, `test_registration_race` |
| F9 | Chunked body bypassed size limit (5 KB passed a 1 KB limit; 300 KB reached Pydantic); malformed `Content-Length` ignored | Pure-ASGI streaming byte counter → 413 mid-stream; malformed/duplicate `Content-Length` → 400; `Connection: close` | `test_body_size_limit_middleware`, `test_body_size_limit` |
| F10 | `GET /conversations` unbounded, no supporting index | Keyset pagination (`before_id`, `limit` 1–100, default 50, ordered by id); composite `(user_id, id)` index built `CONCURRENTLY`, replaces single-column index; response stays a bare list | `test_conversation_repository` (incl. EXPLAIN plan test), `test_conversation_pagination` |
| F10b | Title > 255 chars → HTTP 500 | `max_length=255` | `test_conversation_pagination` |
| A | Replay detection never persisted (revocation rolled back with the failed request); rotation was non-atomic (4 concurrent refreshes → 4 token pairs) | Atomic `UPDATE … WHERE rotated_at IS NULL AND revoked_at IS NULL`; `TokenReuseDetectedError` makes the route commit the revocation before the 401 | `test_refresh_token_replay` |
| B | Per-user rate-limit bucket keyed on first 50 chars of the JWT: 199 users → 36 buckets; one user's burst throttled another | Keyed on the user id from a validly signed token; invalid tokens fall back to per-IP only | `test_rate_limit_user_isolation` |
| C | Calculator `Pow` unbounded; executor timeout cannot interrupt CPU-bound code (`9**9**8` ran 94.8 s vs a 5 s timeout, holding the GIL in a threads-pool worker) | Integer operands/results capped (~3,900 digits), Pow pre-checked by size bound before computing, expression length cap | `test_calculator_limits` |
| D | Worker loaded a conversation's whole history per task | Load ≤ `max_context_tokens + 1` newest rows (result-identical: every message costs ≥ 1 token) | `test_conversation_history_loading` |
| E | Production accepted the `.env.example` placeholder or a short `APP_SECRET_KEY` | Startup refuses it (case-insensitive environment match; message never echoes values); `JWT_ALGORITHM` limited to HS256/384/512 | `test_production_config_safety` |
| F | Out-of-range integer ids → HTTP 500 (e.g. `conversation_id` = 2³¹) | Bounded `Path`/`Query` types → 422 | `test_id_parameter_bounds` |
| G | Unlimited concurrent SSE streams per user (2 DB polls/s each) | Atomic Lua sorted-set cap (default 5/user), self-expiring slots, released in `finally` | `test_stream_concurrency_limit`, `test_stream_limiter` |
| H | `POST /conversations` unthrottled (200 rapid creations → 200× 201) | Existing limiter, default 30/min (`RATE_LIMIT_CONVERSATION_CREATE_PER_MINUTE`) | `test_conversation_creation_rate_limit` |
| I | Argon2 on the event loop; unbounded login fields; structured `extra` log fields dropped | Dedicated 4-thread hashing pool; bounded login fields; extras emitted (audited: no credential in any `extra`) | `test_password_hashing_async`, `test_auth_input_bounds`, `test_structured_logging` |

## 4. Exact files changed vs. the original upload

Computed against the original uploaded archive: **26 modified, 23 added, 0 deleted.**
No pre-existing test was changed or removed; `tests/conftest.py` gained one additive fixture (`independent_session_client`).

**Modified (26):** `.env.example`, `ARCHITECTURE.md`, `DEPLOYMENT.md`, `requirements.txt`,
`app/api/dependencies/rate_limit.py`, `app/api/middleware/body_size_limit.py`, `app/api/routes/auth.py`,
`app/api/routes/chat.py`, `app/api/routes/conversations.py`, `app/api/routes/realtime.py`, `app/core/config.py`,
`app/core/exceptions.py`, `app/core/logging.py`, `app/core/security.py`, `app/domain/conversations/models.py`,
`app/repositories/conversation_repository.py`, `app/repositories/message_repository.py`,
`app/repositories/refresh_token_repository.py`, `app/repositories/user_repository.py`, `app/schemas/auth.py`,
`app/schemas/conversations.py`, `app/services/authentication_service.py`, `app/services/conversation_service.py`,
`app/tools/calculator_tool.py`, `app/workers/tasks.py`, `tests/conftest.py`.

**Added (23):** `requirements-dev.txt`, `app/api/dependencies/params.py`, `app/cache/stream_limiter.py`,
`app/database/migrations/versions/0243361a036e_replace_conversations_user_id_index_.py`, and 19 test files:
`tests/api/` — `test_auth_input_bounds`, `test_body_size_limit`, `test_conversation_pagination`, `test_id_parameter_bounds`, `test_stream_concurrency_limit`;
`tests/security/` — `test_conversation_creation_rate_limit`, `test_rate_limit_user_isolation`, `test_refresh_token_replay`, `test_registration_race`;
`tests/unit/` — `test_body_size_limit_middleware`, `test_calculator_limits`, `test_conversation_history_loading`, `test_conversation_repository`, `test_password_hashing_async`, `test_production_config_safety`, `test_registration_conflict`, `test_stream_limiter`, `test_structured_logging`, `test_user_repository`.

**Behavior changes (accepted by the project owner):** `GET /conversations` returns at most 50 items by default; negative `after_id`
and over-long fields return 422; login passwords over 128 characters return 422; size-limit rejections send `Connection: close`;
`requirements.txt` no longer contains test tooling (use `requirements-dev.txt`).

## 5. Verification status

### (A) Verified by real execution

Environment: Python 3.12.3, PostgreSQL 16.15, Redis 7.0.15, FastAPI 0.141.1, Starlette 1.7.0, SQLAlchemy 2.0.36,
asyncpg 0.30.0, Celery 5.4.0, Alembic 1.14.0, pytest 8.3.4.

* **Full test suite: 299 passed** (`tests/unit` 22 files, `integration` 5, `api` 7, `security` 8 → 42 files) against real PostgreSQL and Redis; no skips.
* **Test-count reconciliation:** original upload 125 → +31 (F9) = 156 → +9 (F8) = 165 → +22 (F10) = 187 → +109 (A, B, C and the
  items already in the workspace: D, E, F, G, I) = 296 → +3 (H) = **299**. Every increase is new test files; none removed.
* **Regression proof:** the new tests were run against the pre-fix code and fail there (F8: 5 failed + 4 errors; F9: 19 failed + 1 error;
  F10 API: 11 failed; D: 7/8; F: 10/17; I-auth: 5/8; G: 2/4; I-logging: 4/6; A and B failed as predicted). **Not** mutation-tested against old code:
  `test_production_config_safety` (checked instead in a real process), `test_stream_limiter` (unit tests of a new module), `test_password_hashing_async` (stable over 6 repeated runs).
* **Migrations:** on a brand-new empty database — upgrade base→head (8 revisions), `alembic check` ("No new upgrade operations detected"),
  full downgrade to base (0 tables), upgrade again; no invalid indexes left by `CONCURRENTLY`; exactly one head `0243361a036e`; chain linear
  (1 root, 0 branch points). `alembic check` re-run clean during packaging preflight.
* **Real multi-process end-to-end run** (uvicorn in `ENVIRONMENT=production` + Celery threads-pool worker + fresh PostgreSQL + Redis, over real sockets): **19/19 checks passed** —
  registration/login, chat through analyzer and worker, calculator `9**9**8` tool call completing in 0.3 s (previously ≈ 95 s), SSE delivery, SSE cap (5 open, 6th → 429) and slot release,
  refresh replay revokes descendants, 4 concurrent registrations → one 201 + three 409, 2 MB chunked body → 413, declared oversized body → 413 (raw socket), id/limit/title validation → 422,
  conversation-creation flood → 429, keyset pagination. Log scan: 0 unhandled exceptions, no token / password / `APP_SECRET_KEY` in any log. SIGTERM shut down API and worker cleanly.
  Production startup refused the placeholder secret, a short secret, and a short secret with `ENVIRONMENT=Production`.
* **Dependency audit** (`pip-audit`, 61 packages): only runtime advisory is `ecdsa` CVE-2024-23342 (no upstream fix; unreachable — see §6). `pip`/`pytest` findings are tooling not shipped in the image.
* **Secret scan** of all packaged text files (private keys, provider keys, JWTs, cloud/GitHub/Slack tokens, credential URLs): 10 hits, all triaged as placeholders or deliberate test sentinels; no real credential.
* **Route inventory** (OpenAPI): 12 operations; unauthenticated are only register/login/refresh (rate-limited) and `/health`, `/ready`.
* **Source-level sweep:** every row-returning read is `LIMIT`-bounded in SQL (the two `GROUP BY` aggregates return one row per distinct model/agent); no request-side string field lacks `max_length`.

### (B) Statically inspected only — NOT executed

* **`Dockerfile`, `docker-compose.yml`, `.dockerignore`, `.env.example` consistency:** YAML structure; `depends_on` targets and `service_healthy`/`service_completed_successfully` conditions; healthchecks present; required `${VAR:?}` variables defined in `.env.example`;
  every `COPY` source exists and is not excluded by `.dockerignore`; multi-stage `builder` → `runtime` wiring; image installs `requirements.txt` only; non-root user; no literal credentials in compose/Dockerfile;
  Postgres/Redis publish no host ports; Alembic `script_location` resolves inside the image layout. **None of this was built or run.**
* **Code reviewed by reading in depth:** authentication, refresh rotation, rate limiter, realtime/SSE, chat service, tool executor and calculator, worker tasks, LLM client, agent tool loop, config/security, middleware, error handling, repositories touched by the fixes.
* **Read only superficially** (covered by the pre-existing tests, not independently audited): agent selector, model router, orchestrator/reviewer internals, execution-metrics logic, prompt text.

### (C) Not verified

* **Docker:** no `docker build`, no `docker compose up`, no container health/network behavior. Docker is unavailable in the producing environment. **Run `docker compose up --build` once before relying on the container setup.**
* **Real OpenRouter / any live LLM provider.** The end-to-end run used a mock OpenAI-compatible provider and `ENABLE_SELF_REVIEW=false`; self-review and multi-agent orchestration were exercised only by the unit/integration tests, never end to end.
* **Load, concurrency-scale and memory testing:** none. Peak memory under many concurrent uploads/streams/logins was not measured.
* A real reverse proxy / TLS termination / `--forwarded-allow-ips` setup; multi-instance horizontal scaling; Redis or PostgreSQL outage and failover behavior in a live deployment; backup/restore.

## 6. Known limitations and documented risks

1. **Login timing:** an unknown username skips Argon2, so response time can reveal whether a username exists. Registration already reveals this (409); constant-time login would add attacker-triggered Argon2 CPU cost.
2. **Usernames are case-sensitive** (`Alice` ≠ `alice`); normalizing is a product decision needing a data migration.
3. **Access tokens outlive a revoked refresh family** until expiry (default 24 h) or logout.
4. **Refresh race is strict:** two concurrent refreshes of one token are treated as a replay — the loser gets 401 and the whole family is revoked (the winner's new token dies too). A legitimate double-submit forces a re-login.
5. **Metrics endpoint has no admin role:** any registered account (registration is open) can read platform-wide aggregate metrics (aggregates only).
6. **Redis-backed controls fail open** (logged) when Redis is unavailable: rate limiter and SSE stream cap.
7. **Behind a reverse proxy** the per-IP rate-limit bucket sees the proxy's address unless uvicorn is run with `--proxy-headers --forwarded-allow-ips=<trusted>` (see `DEPLOYMENT.md`); never trust `*`.
8. **`.env.example` ships throwaway example DB credentials** (`aiagent:aiagent`) for native local runs; Compose overrides it and requires `POSTGRES_PASSWORD`. Use real credentials outside a developer machine; the app cannot validate a DB password.
9. **SSE lifetime cap counts polling intervals, not wall-clock time**; with a very slow database a stream can run slightly past `MAX_STREAM_SECONDS` (its slot still frees at the slot's expiry, so the concurrency cap stays bounded).
10. **Usernames are logged** in two structured events (`registration_failed_duplicate_username`, `user_registered`); deliberately not on failed logins.
11. **Dependency advisory:** `ecdsa 0.19.2` CVE-2024-23342 (no fix; affects ECDSA signing/ECDH only). Unreachable: the app signs with HMAC and `JWT_ALGORITHM` is restricted to HS256/384/512. Re-run `pip-audit` at release time.
12. **`docker-compose.yml` publishes the API on 8000 directly** with no TLS or proxy; production needs a reverse proxy in front.
13. Authenticated read endpoints (list conversations/messages, metrics) are bounded/paginated but not individually rate-limited; the SSE endpoint is concurrency-capped rather than rate-limited.
14. `pytest.ini` is copied into the runtime image although the image has no pytest (harmless).

## 7. Using this package

```bash
tar -xzf AI-Agent-Platform-final.tar.gz && cd AI-Agent-Platform
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt        # requirements.txt alone is what the Docker image installs
cp .env.example .env                       # set APP_SECRET_KEY, DB/Redis settings, OPENROUTER_API_KEY
alembic upgrade head                       # needs PostgreSQL 16 and Redis 7
python -m pytest -q                        # expects 299 passed; truncates tables in DATABASE_URL's database!
docker compose up --build                  # NOT verified by this audit — see §5(C)
```

## Appendix A — SHA-256 of every file in the archive (except this report)

```
95e64da512dcea499bb101df0410ccee236b8fa9a4ea039c19bb9696315220ae  .dockerignore
bb253c5e4cf7eaed29fc2aeef038f9274f8c91ec0d3339347e4fc0354050b11a  .env.example
124267fac0ef34919157158f47e5b71f18781d032689b3105357c594bff749f4  .gitignore
21a435c007b1592623395b4a50f7b4106b9783d9fec0a95d0d251f1efe4e99af  ARCHITECTURE.md
55526980ca15a9e460eedc20c1797cf09b8412264f69ec8f843ffa823bcfce77  DEPLOYMENT.md
95bb1ea54b320d4c48da5ae812c545ad37932c6be6d193ecb01a7c1cd79415f9  Dockerfile
9d3003f202efeb09dfc0009a3cdf76e2ec0e3d72d5f061dcda9747ec2c51b193  alembic.ini
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/__init__.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/agents/__init__.py
0854323cd4eac69ef25cd0235224d2a9822f228348464c0358cc8a5f3b6e0606  app/agents/agent_selector.py
6c58d286a20dffa1add54964e01f88b79b535b449c7591fbb7afa42eb55de79d  app/agents/base_agent.py
4d3475db75dfb81e1e8036c2a1f9212270d659c2015be398cd0564075ff20e2b  app/agents/context_manager.py
5c32b46c837c3a05335ceea7a08aa9956e2c071cabdfd772e0d0f905b942388a  app/agents/model_router.py
c54146791fef409ec446eaaed567a0b327311cccd6b7d7f8d1aa5a5bc3aba9bf  app/agents/multi_agent_orchestrator.py
d6b08f0409f99bd8fc40c26be45a8f1309d5a4b7a9cd053d97f880bf86b6c531  app/agents/registry.py
d9b8f97dc2b11cad73ac6b49bec2b27b43b4cf6d44c02e5b3e8c97b98421fecf  app/agents/reviewer.py
69670fdb6d084c2e6a33eee16ba044cbfc346a864246ed3984b582adf0abac5e  app/agents/self_reviewing_executor.py
46d68f6cebb9ea8fbd66d458471f7c51a60e2f5aea0189c89181eb60139e6bba  app/agents/task_analyzer.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/api/__init__.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/api/dependencies/__init__.py
56cc1d87e4193207d3d524235ab5aa8e00feee5ca5fa1b6ed3a2cc58e7523f21  app/api/dependencies/auth.py
36ac53498decce709085885edeeebf175aef0f49debc1c41eb004693ee5a7ec2  app/api/dependencies/params.py
de61eb144353c8660fd9411e2231508b0ccdd580e88628f2ca66c49d889c573a  app/api/dependencies/rate_limit.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/api/middleware/__init__.py
8a6967bf9d714d03a34797d213c4116328fc0a3d40c260eedf731a859902d935  app/api/middleware/body_size_limit.py
758715eaae85faf4a4b4fa0ed620a0366951bd87c0f361c53be680cbf5f759ae  app/api/middleware/error_handling.py
1dcb46d5b6ffef14824eb96952238e1509aa88e9b555221ef8cb7966bc19dad9  app/api/middleware/request_id.py
104e5750620d568911b74b0b239428b22f10daa61aa3f0ef0321297f837afc18  app/api/middleware/security_headers.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/api/routes/__init__.py
ad7c4e5092ac843cee5d46050f6dab66eaf0676e264c8420c0bae990429b9ccc  app/api/routes/auth.py
3c6c8a8bd731d35c0b7e67b43e95fb7d3b73613918e1e76b09742747aa5e02dc  app/api/routes/chat.py
ee1c4b5055528274387d12cec944b913381f7864c571a1013423a80984d0538f  app/api/routes/conversations.py
ba5953e4f1b20b73a2bdb0084657269457175d88597e9828c37667ebb19e8d6c  app/api/routes/health.py
adda0efe943b86ae3b4dab9f5ad2e33f21c2251198d54564699d851d94d236ec  app/api/routes/metrics.py
9fdcd2bf01a58c4010fac76e5dc46b052eda2db5b27588ac119ea51caaa54815  app/api/routes/realtime.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/cache/__init__.py
f6dc75ed8da5815a4a740143b5dc2cba61944229f649f8cba8a7eb1a8b646ca4  app/cache/redis_client.py
49721555b31b0e3c9cbb9944ff17a25d44a96808812a86200b70a42bb8b021ce  app/cache/stream_limiter.py
155e516695957e902f640594c6a0d3b751e32b6842c8bfced59e48820995f8c6  app/cache/token_revocation.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/clients/__init__.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/clients/llm/__init__.py
dc85392230fe5d3614e9b9ae383a2052439f6f682d9b8ec0d7555e7e9f0a3e9b  app/clients/llm/base.py
2dd4283bc7ebafda1050b3bf9fbdc97dd5a19e59fcb4d9ab7c391ff00feeb268  app/clients/llm/exceptions.py
3a8bcf50d6f347183955f6e1d276f53f05663870f6520c4e1567163b814b1afb  app/clients/llm/openrouter_client.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/core/__init__.py
a110999ce5fe111cbbbf4103d1d3ce24e5e0f58c0cdd6fcc2b2a96d89859c7c0  app/core/config.py
44f470d841b302a238e18b87626a3593170272f91036a1f53bd50a3f0e2f90f8  app/core/exceptions.py
efdbb670d586d0e42ee40314ffec746a214b7fe15885eafccbfa3a5a937c9874  app/core/logging.py
defaa09c888d9e5469e71f218bd7dca4b83290d5c27f54b0a3161e9799d52b04  app/core/security.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/database/__init__.py
53c720dd9e1af2b261c31928b513ddc082c01298f8d8939d449adc45d37fc9fc  app/database/base.py
21256d00ebeabca93fe5384ce62a0913e94c92f7fd21b92715415553fbcf99ae  app/database/migrations/README
510dae5370af1ee91cb0c3bd2b5acad2751e5571883516939797cb2161384be7  app/database/migrations/env.py
304a8bfb6a804e5493f5300e79882c70c9f5bb2e87512f4d16f0e097dddd323f  app/database/migrations/script.py.mako
a0cac60af6a9a8cd0ff99e17019619340a1a7355f30459bfcb549b396128533e  app/database/migrations/versions/0243361a036e_replace_conversations_user_id_index_.py
d22e0b61121a61b6a292b91e4aaa0a8d936af471d4e6ccd0272d83ca42f61bf2  app/database/migrations/versions/1fb0ff7f4b27_add_selected_agent_id_to_messages_for_.py
fafc8ff1666434854d3a2a6a949ba5ac720edfbac3d524dde4a8f4d8f60cb80d  app/database/migrations/versions/22f4fb538a56_add_execution_metrics_table_for_.py
e7c6b25c3d9faea977c9bf2c351101eeded84a9eb8df2bbb41c3c1f37419e3b3  app/database/migrations/versions/3cb700e60365_initial_schema_users_conversations_.py
0e367eee79a45531477da72fa1946d8e3f97d980a5d12274ab2585b4ac59ecf6  app/database/migrations/versions/7e122bca3557_add_messages_updated_at_with_partial_.py
33807c82a0593dc0811b05b42b132c178ccf2da0e382b75523d3dcdf736f3ff2  app/database/migrations/versions/832c372cd152_add_task_analyses_table_for_task_.py
2bb6d671c99fdc5f08cd3f5432ba7b4f010f402ec3b4febf913a6a691108698f  app/database/migrations/versions/cfa7980ea15b_add_refresh_tokens_table_for_token_.py
3ab1a2b581d65421658440dfe25f86c12ca75905f248161e000bb7a3a96f334e  app/database/migrations/versions/ea9f6752de2b_add_selected_model_to_messages_for_.py
b68fdabc1dec8c170bb7b6a02743e38ae92502d877cd9fb0f09316c783d6bd4a  app/database/models.py
eaff3f2be115e44d325bc6a00edfd9ffa7fa8fd34a9c4d53814443dc81699a01  app/database/session.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/domain/__init__.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/domain/conversations/__init__.py
d8bb1be304c4a602d320a1a71759e709e4cab7d1d656f4a6e26fea208d778d44  app/domain/conversations/execution_metric_model.py
3a485663f8802ddd57d56ec4693678e6842473813a5289a42fe3aa44b88266a7  app/domain/conversations/models.py
7689c4fcbb585d5992b03f34e65adf1be7515f1646e88925879dee19230ba198  app/domain/conversations/task_analysis_model.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/domain/users/__init__.py
c878406ab0834bcd29c272821a7e887ed9275b02de5b483821defe9fcec01228  app/domain/users/models.py
62f3cc2cc0699e7073c25cdf0d8864fa3538a2d6d864eff494a18c787a93e73a  app/domain/users/refresh_token_model.py
47ea825005cd2c73be1b788764acbbd64a29f3aad3e68028ec9c6a202e6947f1  app/main.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/repositories/__init__.py
c6c413b2d02813c4963bfd551ae6000f916059b1f413fba4c5ac1486b140d024  app/repositories/conversation_repository.py
e8ccd3b3cbe43a92f0ad0947bec39f9577d07635c18125aa2b8de83cdd5be969  app/repositories/execution_metrics_repository.py
531ccd5d90d58f3b1b8fff708f5755d2f31dfe708e5ba3f2babf245ec1ba44b8  app/repositories/message_repository.py
e7fbed91351c3c62dade8ba458f150ee01b013e8cec311e39ab4419ee60c35b4  app/repositories/refresh_token_repository.py
abaa54901b0bfff69db8533504c3c27bb3faf4d5df9cea28350df5a91e29a59c  app/repositories/task_analysis_repository.py
a73c9ba4ecd9fe8c6c2c40827a60a5bab4553510335ab9a7f2aaec65bc316b09  app/repositories/user_repository.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/schemas/__init__.py
93332ddccdd5ec24432dc8438827de18af9a384fa0c892ca5e8a24ed5b0d2452  app/schemas/auth.py
3a9928b8152f74724fce071abf95c4c5714e678795e43685e5d10fb8cf67af88  app/schemas/chat.py
588e325f0772b9b02d8fc0a7829d1d6b1f8e7ac48cdedd8a15963e1c68c64579  app/schemas/conversations.py
7e82acb8b69a301bda359a51cf0491e94e12b43ef70a1fe2dc0ce37155da8d6f  app/schemas/review.py
2bdb2a25a944b2b93a58794e60c8065326c8953d43b0da94e5b633337c7cb419  app/schemas/task_analysis.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/services/__init__.py
732525ff3e1721c71f11b94b252f0e402312400338b533141fba21e189831d92  app/services/authentication_service.py
a455dbffa3572c32300c9327c5f947aac4c1e5657d1b2e9149241c8617710d90  app/services/chat_service.py
c0b2f16da230f05d4980f975b9c5682c64626f11a987b41e01c0e04bca2c2747  app/services/conversation_service.py
b76adbbd314feb26a1c7f775c0180a79b1ec39af82027785164e6ee055023cf4  app/services/task_queue.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/tools/__init__.py
6e871a9436a192d4d9eb1787211584bb87ee5a27e9783e2b143170482c5e41a7  app/tools/base.py
260eb0ea06fc45862afe7ce1d3e2456c11b9cc24aa1cb334821838d501d3cc13  app/tools/calculator_tool.py
b159f6c4b668b8fccbda4e5e483ab9e78fa2872b234c05051e08bd40950e573f  app/tools/datetime_tool.py
cac3f7cabea4c7046805a61c795fd1c72a85d2038cc1585ec65349018ff4eb88  app/tools/executor.py
1618f5ec4e7599220cee8bbc2c4bf3153fc8c2a155d7b17574a7df16b767d7e1  app/tools/registry.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  app/workers/__init__.py
164a6c478fc6b7761d17cf5397272e8041a7b2fde5ed1080801921b85e56302a  app/workers/async_bridge.py
4cd1731db4e7df3cd12c032d97bade6f1fdd5e6222c85070aea4c8e2d9d15713  app/workers/celery_app.py
5711a091292429c0b175e74e9e8d3143a09381f767fc6b68f1447a91ec4b04d2  app/workers/queue.py
6701c991e3c7d0090627143a41d6ebb06197a87c55f42ddb465965d498f0507a  app/workers/tasks.py
c89e8727a624269f8d43e7fb093fdc52cd589d02c86b92295139c5034a469247  docker-compose.yml
b750327494d139d3e5718fcf3585d0f6adb33caae8cb48a08be1337b4734b1a8  pytest.ini
200cee5941a755abeaa7a7477a2878c5154cb6b2e37370cfb4028bf1717ea4d5  requirements-dev.txt
644c871942673f86f83c0d6ee02f2af77fcfb769cc8b6efd0ce8eb818f409859  requirements.txt
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  tests/__init__.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  tests/api/__init__.py
d34f97428d79ae8f3ffb95b42b270d96b42478ffec797fc3ebd81c9349541665  tests/api/test_auth_and_chat.py
e1ea81b3e59c00d4b3dbe368eeae2b65b065a305f12eae2a69900564d1184b49  tests/api/test_auth_input_bounds.py
7286c324c6ec6a6fc2b00f8fab3db2cc34ae75fd17603688507fb6531b5438a4  tests/api/test_body_size_limit.py
f0968550ba81f07e569e67ce4f583919875437881e88497085a65143a0463cc4  tests/api/test_conversation_pagination.py
93757102e57f6bc4c34cc5132d665f87e3a0ef872387ca8025ccb393efd7affd  tests/api/test_id_parameter_bounds.py
b7f6984c0ab7e2b20850834bf99d124f22ac5e44e8c1b012db74a75b3c02feff  tests/api/test_realtime.py
45969ab518ae8a7e73b8b8ea099840a6230c17caea250516524ce16458a3d89e  tests/api/test_stream_concurrency_limit.py
89a04f9a14ab2fde84cef463565a856c2a93938a343d8619779bcb8a549fcac4  tests/conftest.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  tests/integration/__init__.py
114bb61106d9c370ce61708b78305ab1fc901888a3767a043c87b925e9d4e89e  tests/integration/test_manual_overrides.py
7b1d73d32de69478cd627da70ccf4ca848b240a88b6f986cd0d38feae61143b5  tests/integration/test_request_id_propagation.py
ff0d68b8f2600ee10156105038a44fac4fb98f0733390c4b8ef9c78a7d8a1f5f  tests/integration/test_task_analysis_persistence.py
af00ed5931bf6b6a623ef0fd69ad174f0b07d5dea4640bec974db01e9b018e40  tests/integration/test_task_idempotency.py
4bd70cf58ecf588023c932f0371402174ca1092fb32cc63045bd1f162805b5e6  tests/integration/test_tool_calling.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  tests/security/__init__.py
9ff7bff4b5db7d38ee47315527e45fbd3584177b36a957f63978df7c8eceb57c  tests/security/test_conversation_creation_rate_limit.py
b446accb78ec443645dd54d1ec9be42ced42a9c358a8351307bec59ab2fdc760  tests/security/test_idor_and_auth.py
5fd456bed0a8d2504e80a7837792a93ca3bdb4c9f7c8d5b6d1d259af8f6e166f  tests/security/test_rate_limit_user_isolation.py
59914bbfe3a61c6f667ed6dd7373448853d7c30980abbd186f6931f9efbaf81f  tests/security/test_rate_limiting.py
cec6edaed4ca447ee3329477ce481bf9e1fbacd773b48d32376daa97e547253f  tests/security/test_refresh_token_replay.py
415bb56834dbd1db1b6c6e42637c289bfae64066119293ba26feb77cd58fb654  tests/security/test_refresh_token_rotation.py
5eaaf88f8ed2e0fe791b58400ead00da1793b09d5651ddedac09875bedbf8faa  tests/security/test_registration_race.py
0437b9d2c5ae54e893b27098b6f081c4a2b5b2f55a636d8dca4ed44684c7a885  tests/security/test_token_revocation.py
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  tests/unit/__init__.py
a8fee21420a579df561956d9d2f6babb8374172af150d7c489c2eb2711ab72ac  tests/unit/test_agent_permissions.py
bf037f14f88dba42dcfbef949fe9720e37199c097bfab55149622857d36eae7a  tests/unit/test_agent_selector.py
4e192405ad11ac792ce66d6698bc2b8083e8d00a412fe306cd1881cc0bf72cfc  tests/unit/test_body_size_limit_middleware.py
77ffe5b91a82b4be8999b6e80ad539e75827836296bb8f44fec2662b0bdfbf70  tests/unit/test_calculator_limits.py
3a9ba077fd5aed871a9d07d14ca6dd05881106b64aa68994d5874a7d17783732  tests/unit/test_context_manager.py
fc2b31e751bbee2b965c549c27eea391936d3d67c96937e15e586eb43cfd0a3d  tests/unit/test_conversation_history_loading.py
955ab17bd0ecdb5e2eb140d106b58b0b371bd741c04423d161961930afbb9b54  tests/unit/test_conversation_repository.py
d3dafe13980524dc92782a95152e2ed354f8f9ec466b2c0d82f72f178eae78fc  tests/unit/test_execution_metrics.py
cab7f0f38142b2b115e55773ad3fa2fe9545991a0fe1289b169eb07fe85127fe  tests/unit/test_message_repository.py
7242bbbc5a6a11f565a6237ad70a1ffb29e4b2df574d792a00dcf9345c64aae6  tests/unit/test_model_router.py
c152d6ddd7c32fac4f0cac7db54fa282b58cea8442645e09f27c7f8bdbe6a4af  tests/unit/test_multi_agent_orchestrator.py
d2190c080a88112a37e62470cc7670e91bc4904f52b41952c76952391abec4c5  tests/unit/test_openrouter_client_usage_logging.py
b0a102c8b17357fa8e14ab33d9056337d458225d7bee285d1ae215be008a31b2  tests/unit/test_password_hashing_async.py
bbb9a25794184eb5b29093f8d9661e4cfd8ded8ac0fde9e76861ea56bee63280  tests/unit/test_production_config_safety.py
eb54b790d8c2448e261fbea1afc9ae59f26f101fe5b40a371dd183643facd347  tests/unit/test_registration_conflict.py
d511d8a63c1227e39ed3b1f06aebb119d5a11e735f3492bc930d3f5847017e8b  tests/unit/test_security.py
112e6fbe642ddf1ae1886835d054ea36635ea6def3092e97a7514affd4ac3975  tests/unit/test_self_review.py
8d9fb3661af515c6aa6399eef457ad4653a4fff202b5b24962b3fa6af4e0ff27  tests/unit/test_stream_limiter.py
8fa79f1515a4fc0bb3d34fa481bdbb0b80b73de29da6a34b5829dea45c167ec8  tests/unit/test_structured_logging.py
a0bb48c3f4803cfb2493353fd165f5959eba9990d62e17a39feccf3962b5a9ae  tests/unit/test_task_analyzer.py
5ee01e616c387eff2e0d7da05c9a8c4058a760cee6ced25aaa35a91aae8d62e8  tests/unit/test_tools.py
eea3799ca2d748c97e26e7ccfb20298e6d4440b39b123a5a557adaac48c5a793  tests/unit/test_user_repository.py
```
