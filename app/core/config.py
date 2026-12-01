"""Single source of truth for all configuration.

No module in this codebase is permitted to call os.getenv() directly.
Everything reads from this Settings object, imported via get_settings().
"""
import json
import math
from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"

    # Security / auth
    app_secret_key: str
    # Secret rotation window: comma-separated PREVIOUS APP_SECRET_KEY values.
    # They are accepted for verification/decryption only (access tokens,
    # stored credentials, audit seals); everything new uses app_secret_key.
    # Run `python -m app.maintenance.rotate_secrets` to re-encrypt stored
    # credentials, then remove the previous key. See docs/OPERATIONS.md.
    app_secret_key_previous: str = ""
    # HMAC family only. app_secret_key is a shared secret, so asymmetric
    # algorithms (RS*/ES*) could never work with it anyway -- and "none" or a
    # typo must fail at startup, not at the first login.
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_expire_minutes: int = 1440

    # Refresh tokens (Master Spec Sec. 12: refresh token rotation,
    # token revocation). Long-lived, opaque (not JWTs -- no reason to
    # embed claims in something whose only job is "prove you logged in
    # recently, get a new access token"), single-use with rotation:
    # each refresh issues a new access token AND a new refresh token,
    # invalidating the one just used. Reuse of an already-rotated
    # refresh token is treated as a stolen-token signal and revokes
    # the entire token family.
    refresh_token_expire_days: int = 30

    # Token-aware chat context management (Master Spec Sec. 50: "Do
    # not load unlimited history into model context"). A char-based
    # estimate (chars_per_token_estimate) is used rather than a real
    # tokenizer: this platform is provider-agnostic (Sec. 16) and
    # different models/providers use different tokenizers, so no
    # single exact token count is even well-defined across providers.
    # The ~4-chars-per-token ratio is the standard, widely-cited
    # approximation for English text and is deliberately conservative
    # (undercounts available budget rather than overcounts, so a
    # request is never sent that actually exceeds a real limit due to
    # estimation error in the permissive direction).
    max_context_tokens: int = 8000
    chars_per_token_estimate: int = 4

    # Database
    database_url: str

    # Redis (rate limiting + Celery broker)
    redis_url: str
    celery_broker_url: str

    # LLM provider
    openrouter_api_key: str
    openrouter_model: str = "deepseek/deepseek-chat"
    openrouter_base_url: str = "https://openrouter.ai/api/v1/chat/completions"
    # Groq (OpenAI-compatible). Served through the same LLMClient
    # (OpenRouterClient dispatches by model id): a model id "groq/<name>"
    # is sent to GROQ_BASE_URL as "<name>" with GROQ_API_KEY. GROQ_MODELS
    # (comma-separated Groq model names) join the selectable allow-list
    # only when GROQ_API_KEY is set. Groq models have no built-in price:
    # unless listed in MODEL_PRICING they are recorded as unpriced.
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1/chat/completions"
    groq_models: str = "llama-3.3-70b-versatile,llama-3.1-8b-instant"
    # PER-OPERATION network timeout (connect / each read / each write).
    # It does NOT bound a whole request: a provider that keeps trickling
    # bytes (OpenRouter sends keep-alive whitespace while a model is
    # queued) resets it on every chunk.
    llm_request_timeout_seconds: float = Field(default=30.0, gt=0)
    # TOTAL wall-clock deadline for one provider request, enforced in
    # OpenRouterClient._post. Expiry closes the connection and raises
    # ProviderTimeoutError.
    llm_request_total_timeout_seconds: float = Field(default=90.0, gt=0)
    # Token streaming (app/clients/llm/base.py TextStream). When enabled,
    # the worker asks the provider for an incremental (stream=true)
    # completion for the reply the user reads, and persists the text as
    # durable ``reply_delta`` execution events. Disabled, every call is
    # a single non-streaming request and the reply arrives whole.
    llm_streaming_enabled: bool = True
    # Coalescing window for persisted reply deltas: text that arrives
    # within it is written as one event (one INSERT + commit). The first
    # delta of every segment is written immediately.
    llm_stream_flush_interval_ms: int = Field(default=100, ge=0, le=5000)

    # Dependency circuit breakers (app/core/circuit_breaker.py). N consecutive
    # dependency-health failures open the circuit; it probes again after the
    # reset timeout. 0 failures threshold is rejected at startup.
    circuit_failure_threshold: int = Field(default=5, ge=1, le=100)
    circuit_reset_timeout_seconds: float = Field(default=30.0, gt=0, le=600)

    # Celery queue names per class of work (isolation). Defaults keep the
    # legacy single "chat" queue; every name set here MUST have a consumer.
    queue_control: str = Field(default="chat", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    queue_jobs: str = Field(default="chat", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    queue_billing: str = Field(default="chat", pattern=r"^[a-z][a-z0-9_-]{0,31}$")

    # Status record written by scripts/backup.sh (mount it read-only into the
    # API/worker). Empty = backup freshness is not monitored from this stack.
    backup_status_file: str = ""

    # Operations (Phase 15). See docs/OPERATIONS.md.
    # Statements slower than this are logged (parameters never included) and
    # counted in aiagent_db_slow_queries_total.
    db_slow_query_ms: int = Field(default=500, ge=1)
    db_pool_size: int = Field(default=10, ge=1, le=200)
    db_max_overflow: int = Field(default=10, ge=0, le=200)
    db_pool_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    db_pool_recycle_seconds: int = Field(default=1800, ge=30)
    # Per-process Prometheus endpoint of a Celery worker (0 = off). Serves
    # operational aggregates only; bind to a private network interface.
    worker_metrics_port: int = Field(default=0, ge=0, le=65535)
    worker_metrics_bind: str = "0.0.0.0"
    # Liveness record each worker process refreshes in Redis (TTL = 3x).
    worker_heartbeat_interval_seconds: float = Field(default=15.0, gt=0)
    # Seconds the API/worker waits for in-flight work on SIGTERM.
    shutdown_grace_seconds: float = Field(default=25.0, ge=0, le=300)
    # Alerting (app/services/alerting_service.py).
    alert_evaluation_interval_seconds: float = Field(default=60.0, ge=10)
    alert_webhook_url: str = ""
    alert_webhook_secret: str = ""
    alert_default_cooldown_seconds: int = Field(default=900, ge=60)
    # Deployment identity surfaced by /api/v1/admin/ops/summary (set by CI/CD).
    release_version: str = ""
    release_commit: str = ""
    # Baked into the image at build time (Dockerfile ARGs) -- the fallback when
    # the deployment does not set RELEASE_*.
    build_version: str = ""
    build_commit: str = ""

    @property
    def effective_release_version(self) -> str:
        return self.release_version or self.build_version or "dev"

    @property
    def effective_release_commit(self) -> str:
        return self.release_commit or self.build_commit

    # Task Analyzer (runs synchronously inside POST .../messages, so it is
    # bounded more tightly than a worker-side generation).
    # Model: empty = use model_for_low_complexity. Must be a model that
    # answers directly: a reasoning model can spend the whole
    # task_analysis_max_tokens budget on reasoning and return no content,
    # which fails every chat request (analysis is fail-closed).
    task_analysis_model: str = ""
    # Hard cap on the analyzer's output. The verdict is a small JSON
    # object (~60-150 tokens); the cap stops a verbose model from turning
    # it into a long, slow generation. A truncated verdict is rejected.
    task_analysis_max_tokens: int = Field(default=400, gt=0)
    task_analysis_timeout_seconds: float = Field(default=30.0, gt=0)

    # Adaptive Model Router (Master Spec Sec. 17-19): per-complexity
    # model overrides. Default all three to the same base model --
    # this platform currently has one real provider/model configured,
    # so there is nothing to differentiate between yet. The mechanism
    # is real and functional (deterministic complexity -> model
    # mapping, genuinely used by the worker); differentiated model
    # tiers become meaningful the moment an operator sets these to
    # different values, with no code change required.
    model_for_low_complexity: str = "deepseek/deepseek-chat"
    model_for_medium_complexity: str = "deepseek/deepseek-chat"
    model_for_high_complexity: str = "deepseek/deepseek-chat"

    # Additional models an operator permits for MANUAL override beyond
    # the three tier models above (comma-separated). A manual
    # preferred_model must be in the allow-list -- this is a real
    # policy boundary, not decorative: it stops a client from pointing
    # the platform at an arbitrary/unbudgeted model string.
    allowed_models_extra: str = ""

    # Model pricing for usage tracking: a JSON object mapping the exact
    # provider model id to {"input_per_token": <USD>, "output_per_token":
    # <USD>} (USD per single token, both keys required, >= 0).
    # A model that is NOT listed is "unpriced": its usage is recorded with
    # cost 0 and marked pricing_status=unconfigured -- prices are never
    # guessed. A free model must be listed explicitly with 0/0 to be
    # distinguishable from an unpriced one. Malformed JSON or a malformed
    # entry stops the process at startup instead of silently zeroing cost.
    model_pricing: str = "{}"

    # CORS -- comma-separated list of allowed origins. Empty means no
    # cross-origin access permitted (safe default). Never "*" in
    # production -- validated in main.py at startup.
    cors_allowed_origins: str = ""

    # Trusted hosts for Host header validation (production only).
    # Comma-separated list of allowed hostnames/IPs. Empty means no
    # validation (development only). In production, must be explicitly set.
    trusted_hosts: str = ""

    # Proxy headers -- trusted reverse proxy IP ranges (CIDR).
    # When set, X-Forwarded-* headers from these IPs are trusted for
    # client IP, scheme, and host. Never trust arbitrary client headers.
    proxy_trusted_ips: str = ""

    # Maximum accepted request body size, enforced before any route or
    # validation logic runs -- a cheap defense against oversized-body
    # resource-exhaustion attempts.
    max_request_body_bytes: int = 1_000_000

    # Developer API keys (app/core/api_keys.py)
    api_key_default_rate_limit_per_minute: int = 120
    api_key_max_rate_limit_per_minute: int = 3000
    api_key_max_active_per_user: int = 20
    api_key_max_lifetime_days: int = 365
    api_key_rotation_grace_hours: int = 24

    # Outbound webhooks (app/services/webhook_service.py)
    webhook_max_endpoints_per_user: int = 10
    webhook_max_attempts: int = 8
    webhook_request_timeout_seconds: float = 10.0
    webhook_dispatch_interval_seconds: float = 5.0
    webhook_dispatch_batch_size: int = 50
    webhook_attempt_lease_seconds: int = 120
    webhook_disable_after_failed_deliveries: int = 10
    webhook_delivery_retention_days: int = 30

    # Rate limiting
    rate_limit_login_per_minute: int = 5
    rate_limit_chat_per_minute: int = 20
    # Creating a conversation is an authenticated write costing a row each
    # time, and registration is open: without a cap any account can grow the
    # table without bound. Far above any interactive use.
    rate_limit_conversation_create_per_minute: int = 30
    # Workspace/project creation limits -- authenticated writes with
    # real cost (DB row + cascade). Kept low to prevent enumeration and
    # unbounded growth.
    rate_limit_workspace_create_per_minute: int = 10
    rate_limit_project_create_per_minute: int = 20
    # Sandbox execution limits -- authenticated writes with real cost
    # (container spawn + resource allocation). Kept low to prevent abuse.
    rate_limit_sandbox_create_per_minute: int = 10

    # Sandbox execution. The workspace root must be an absolute path that
    # is visible at the SAME path to both the sandbox worker and the Docker
    # daemon; Compose bind-mounts the host directory identically so a
    # bind-mount source never resolves to a different directory on the
    # daemon host. The seccomp profile is read by the Docker CLI, while the
    # AppArmor profile is loaded on the host (C4 remains blocked).
    sandbox_workspace_root: str = "/tmp/ai-agent-sandbox-workspaces"
    sandbox_seccomp_profile: str = "/etc/docker/seccomp-profile.json"
    sandbox_apparmor_profile: str = "docker-sandbox"
    # Deployment scope for sandbox containers. Every container is labelled
    # ai-agent.sandbox.instance=<this>, and the orphan reaper only considers
    # containers carrying its own value: several deployments (production,
    # staging, rehearsals) can share one Docker host without reaping each
    # other's containers, whose sandbox ids collide across databases.
    sandbox_instance_id: str = Field(
        default="ai-agent-platform", pattern=r"^[a-z0-9][a-z0-9_.-]{0,62}$"
    )

    # Orphan sandbox reaper (app/workers/sandbox_reaper.py). A sandbox row,
    # container or workspace still present timeout_seconds + grace after it
    # started is treated as abandoned by a dead worker. The grace must
    # cover the worker's own kill + cleanup (bounded by
    # SANDBOX_CLEANUP_TIMEOUT_SECONDS + probe) with room for a slow
    # database round-trip, so a live execution is never reaped.
    sandbox_reaper_grace_seconds: float = Field(default=120.0, ge=60)
    sandbox_reaper_interval_seconds: float = Field(default=60.0, gt=0)
    integration_health_interval_seconds: int = Field(default=900, ge=60)
    # Deleted organizations are purged (data removed, audit trail kept) only
    # after this retention window; the sweep runs at the interval below.
    org_purge_retention_days: int = Field(default=30, ge=0, le=365)
    org_purge_interval_seconds: int = Field(default=3600, ge=60)
    sandbox_reaper_batch_size: int = Field(default=20, gt=0, le=100)

    # Maximum simultaneously open SSE streams per user (see
    # app/cache/stream_limiter.py).
    max_concurrent_streams_per_user: int = 5
    # SSE delivery: streams wake on a Redis Pub/Sub notification
    # (app/cache/event_notifier.py) and re-read PostgreSQL; this is the
    # durable fallback poll while that subscription is healthy. While it
    # is not (Redis down, reconnecting), streams poll every 0.5 s.
    sse_fallback_poll_seconds: float = Field(default=2.0, ge=0.1, le=30.0)

    # Celery task behavior
    celery_task_soft_time_limit: int = 45
    celery_task_time_limit: int = 60
    celery_task_max_retries: int = 3
    # Wall-clock bound for ONE attempt of a chat execution (all agent,
    # tool, review and orchestration steps together). This is the bound
    # that actually applies: the worker uses Celery's threads pool, where
    # celery_task_soft_time_limit / celery_task_time_limit above are NOT
    # enforced (Celery can only interrupt prefork child processes). It is
    # enforced with asyncio cancellation inside the task's own event loop
    # (see app/workers/tasks.py). An orchestrated run makes up to ~6+
    # sequential provider calls, so this must be several times
    # llm_request_total_timeout_seconds.
    chat_execution_timeout_seconds: float = Field(default=300.0, gt=0)

    # Stale-execution recovery (app/workers/execution_recovery.py). A
    # worker refreshes its execution's lease every heartbeat interval; the
    # reaper treats a 'running' execution with no heartbeat for
    # execution_stale_after_seconds as abandoned by a dead worker. The
    # stale threshold must be several heartbeats (enforced at startup:
    # >= 3x) so a slow database round-trip or a brief stall can never make
    # a live execution look stale.
    execution_heartbeat_interval_seconds: float = Field(default=15.0, gt=0)
    execution_stale_after_seconds: float = Field(default=120.0, gt=0)
    # A 'pending' execution whose task was already published but that no
    # worker claimed for this long is treated as a lost task and
    # re-published. Must comfortably exceed the worker's retry backoff
    # (60s max) and normal queueing delay.
    execution_pending_stale_after_seconds: float = Field(default=600.0, gt=0)
    # Executions older than this are failed instead of retried. The retry
    # budget itself is celery_task_max_retries (one policy for provider
    # retries and crash recoveries).
    execution_recovery_max_age_seconds: float = Field(default=3600.0, gt=0)
    execution_recovery_interval_seconds: float = Field(default=30.0, gt=0)
    execution_recovery_batch_size: int = Field(default=50, gt=0)

    # Execution-event retention (app/services/execution_event_retention.py).
    # Only TERMINAL executions (completed/failed/cancelled; never reopened)
    # whose completed_at is older than the window are touched, and each
    # execution is processed atomically under its row lock.
    #   * compaction: after execution_event_delta_retention_hours the
    #     ``reply_delta`` rows are deleted -- the reply is stored on the
    #     message and in ``message_update``, which always supersede them.
    #   * archiving: after execution_event_archive_after_days the remaining
    #     events move to execution_events_archive (read back transparently).
    # Archived events are kept until their conversation/user is deleted.
    execution_event_retention_enabled: bool = True
    execution_event_delta_retention_hours: float = Field(default=24.0, ge=1)
    execution_event_archive_after_days: float = Field(default=30.0, ge=1)
    execution_event_retention_interval_seconds: float = Field(default=300.0, gt=0)
    # Executions per transaction, and at most this many batches per tick
    # (the next tick resumes; nothing is lost by stopping early).
    execution_event_retention_batch_size: int = Field(default=200, ge=1, le=5000)
    execution_event_retention_max_batches: int = Field(default=20, ge=1, le=1000)

    @model_validator(mode="after")
    def _event_archive_after_compaction(self) -> "Settings":
        if self.execution_event_archive_after_days * 24 < self.execution_event_delta_retention_hours:
            raise ValueError(
                "EXECUTION_EVENT_ARCHIVE_AFTER_DAYS must not be shorter than "
                "EXECUTION_EVENT_DELTA_RETENTION_HOURS"
            )
        return self

    # Transactional outbox poller. A dedicated Celery Beat process runs
    # process_outbox on this interval; the batch bounds how many rows one
    # tick can lock/publish so a backlog never blocks a single cycle.
    outbox_poll_interval_seconds: float = 2.0
    outbox_batch_size: int = 50

    # Celery worker execution model. See app/workers/celery_app.py for
    # the full reasoning; summary: threads pool because the workload
    # (LLM HTTP call + DB call) is I/O-bound, and each thread gets its
    # own isolated asyncio.run() loop via async_bridge.run_async().
    celery_worker_pool: str = "threads"
    celery_worker_concurrency: int = 8
    # Restarts a worker process after N tasks, bounding the effect of
    # any slow memory growth in long-running async/HTTP client state.
    celery_worker_max_tasks_per_child: int = 200

    # Self-Review / Self-Correction (Master Spec Sec. 32-33). An
    # off-switch is provided since review doubles LLM calls per
    # message on the happy path (draft + review, more if correcting)
    # -- a real cost/latency trade-off an operator may want control
    # over, not decorative configurability.
    enable_self_review: bool = True
    self_review_max_corrections: int = 1


    # ------------------------------------------------------------------
    # Model fallback. A JSON object mapping a model id to the ordered
    # list of models to try when a call to it fails with a provider
    # error, timeout or rate limit, e.g.
    #   {"openai/gpt-4o": ["anthropic/claude-sonnet-4"], "*": ["deepseek/deepseek-chat"]}
    # "*" applies to any model without its own entry. Empty = no fallback
    # (a provider failure is retried/failed exactly as before). Every
    # fallback model is implicitly permitted for execution but is only
    # costed if it also has a MODEL_PRICING entry.
    model_fallbacks: str = "{}"

    # ------------------------------------------------------------------
    # Usage quotas (app/services/quota_service.py). Platform defaults; a
    # per-user row in user_quotas overrides any of them. 0 = unlimited.
    quota_default_monthly_tokens: int = Field(default=0, ge=0)
    quota_default_monthly_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
    quota_default_daily_messages: int = Field(default=0, ge=0)

    # ------------------------------------------------------------------
    # Billing (app/services/billing_*.py, app/billing/). BILLING_PROVIDER:
    #   disabled -- plans are visible, checkout is unavailable (default)
    #   test     -- in-process provider, no network and no money; checkout
    #               is confirmed through the SAME signed-webhook pipeline
    #               (refused when ENVIRONMENT=production)
    #   stripe   -- Stripe REST API. sk_live_ keys are refused unless
    #               BILLING_ALLOW_LIVE=true, so a stray live key can never
    #               start charging by accident.
    # Provider secrets come from the environment only; they are never
    # stored in the database or logged.
    billing_provider: str = "disabled"
    billing_allow_live: bool = False
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_api_base: str = "https://api.stripe.com"
    stripe_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    billing_webhook_tolerance_seconds: int = Field(default=300, ge=30, le=3600)
    billing_webhook_max_attempts: int = Field(default=8, ge=1, le=50)
    billing_webhook_max_body_bytes: int = Field(default=262_144, ge=1024, le=2_097_152)
    # Days a past_due subscription keeps its plan before falling back to Free.
    billing_past_due_grace_days: int = Field(default=7, ge=0, le=60)
    billing_success_url: str = "http://localhost:3000/billing?checkout=success"
    billing_cancel_url: str = "http://localhost:3000/billing?checkout=cancelled"
    billing_portal_return_url: str = "http://localhost:3000/billing"
    # Platform share of a paid marketplace sale, in basis points (3000 = 30%).
    marketplace_platform_fee_bps: int = Field(default=3000, ge=0, le=10_000)

    # ------------------------------------------------------------------
    # File storage (app/services/file_storage.py). An absolute directory
    # that the API and the chat worker both mount; Compose backs it with
    # a named volume. Uploads are limited per file and by type.
    file_storage_root: str = "/var/lib/ai-agent/files"
    # "local" (the default; file_storage_root on a shared volume) or "s3"
    # (any S3-compatible store: AWS S3, MinIO, ...). Object keys are the
    # same server-generated keys in both, so switching backends needs the
    # blobs copied (python -m app.maintenance.migrate_file_storage) but no
    # database change.
    file_storage_backend: Literal["local", "s3"] = "local"
    s3_bucket: str = ""
    # Empty = AWS. Set for MinIO / other S3-compatible endpoints.
    s3_endpoint_url: str = ""
    s3_region: str = "us-east-1"
    # Empty keys = the AWS default credential chain (instance/task role).
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    # Optional key prefix inside the bucket (no leading slash).
    s3_key_prefix: str = ""
    # MinIO and most self-hosted stores need path-style addressing.
    s3_use_path_style: bool = False
    # Server-side encryption requested on every write: "", "AES256" or "aws:kms".
    s3_server_side_encryption: Literal["", "AES256", "aws:kms"] = ""
    # Production refuses a plain-http endpoint unless this is set explicitly
    # (e.g. MinIO reachable only on a private Compose network).
    s3_allow_insecure_endpoint: bool = False
    s3_timeout_seconds: float = Field(default=30.0, gt=0)
    max_upload_bytes: int = Field(default=10_000_000, gt=0)

    # Web Push (VAPID). All three unset = push delivery disabled; devices can
    # still register and clients still receive notifications over SSE/sync.
    vapid_public_key: str | None = None
    vapid_private_key: str | None = None
    vapid_subject: str | None = None
    # Native push. Each provider is disabled unless ALL its settings are set.
    # FCM: path to a Firebase service-account JSON (never the JSON itself).
    fcm_service_account_file: str | None = None
    # APNs token auth: .p8 key file, its key id, the Apple team id and the
    # app bundle id (apns-topic). apns_use_sandbox selects the dev gateway.
    apns_key_file: str | None = None
    apns_key_id: str | None = None
    apns_team_id: str | None = None
    apns_topic: str | None = None
    apns_use_sandbox: bool = False
    # Celery: how long a task waits for its after-commit pushes before its
    # event loop closes; unfinished pushes are then cancelled (and logged).
    push_drain_timeout_seconds: float = Field(default=30.0, gt=0)
    # Outbound email (notification delivery). Disabled unless smtp_host and
    # smtp_from_address are both set. smtp_security: "starttls" (port 587),
    # "ssl" (implicit TLS, port 465) or "none" (only for a private relay).
    # The password is read from smtp_password_file (never inlined).
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, gt=0, le=65535)
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_username: str | None = None
    smtp_password_file: str | None = None
    smtp_from_address: str | None = None
    smtp_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    # Absolute web-app URL used for links inside emails (empty = no link).
    public_app_url: str = ""
    # How long deletion tombstones stay available to syncing clients.
    sync_tombstone_retention_days: int = Field(default=90, gt=0)
    max_files_per_project: int = Field(default=200, gt=0)
    # Upper bound on the text kept from one file (characters).
    max_extracted_text_chars: int = Field(default=200_000, gt=0)
    # Characters of attached-file text placed into one prompt.
    max_attachment_context_chars: int = Field(default=12_000, gt=0)
    max_attachments_per_message: int = Field(default=5, gt=0, le=20)
    file_processing_timeout_seconds: float = Field(default=180.0, gt=0)
    rate_limit_file_upload_per_minute: int = 20
    # Project knowledge base (app/services/project_knowledge_service.py).
    # Files are split into chunks of about knowledge_chunk_chars with an
    # overlap; at most knowledge_max_embedded_chunks of a file get an
    # embedding (the rest are full-text searchable only). Each chat
    # turn in a project receives up to knowledge_retrieval_limit chunks,
    # bounded to knowledge_context_chars characters in total.
    enable_project_knowledge: bool = True
    knowledge_chunk_chars: int = Field(default=1500, ge=200, le=8000)
    knowledge_chunk_overlap_chars: int = Field(default=200, ge=0, le=2000)
    knowledge_max_embedded_chunks: int = Field(default=200, ge=0, le=2000)
    knowledge_embed_concurrency: int = Field(default=4, ge=1, le=16)
    knowledge_retrieval_limit: int = Field(default=5, ge=0, le=20)
    knowledge_context_chars: int = Field(default=6000, ge=500, le=50_000)
    knowledge_max_distance: float = Field(default=0.7, gt=0, le=2)
    rate_limit_knowledge_search_per_minute: int = 60

    # ------------------------------------------------------------------
    # Human-in-the-loop tool approvals. A tool call that needs approval
    # waits this long for the owner's decision, then expires (treated as
    # rejected). Must leave room inside chat_execution_timeout_seconds.
    approval_timeout_seconds: float = Field(default=120.0, gt=0)
    approval_poll_interval_seconds: float = Field(default=1.5, gt=0)

    # http_fetch tool (app/tools/http_fetch_tool.py): response size cap
    # and total deadline. The tool always requires approval.
    http_fetch_max_bytes: int = Field(default=200_000, gt=0)
    http_fetch_timeout_seconds: float = Field(default=4.0, gt=0, le=5)

    # ------------------------------------------------------------------
    # Long-term memory (app/services/memory_service.py).
    enable_long_term_memory: bool = True
    # OpenAI-compatible embeddings endpoint. Empty key = reuse
    # OPENROUTER_API_KEY. If the endpoint is unreachable or returns a
    # vector of the wrong width, memories are stored without an
    # embedding and found by full-text search instead.
    embedding_base_url: str = "https://openrouter.ai/api/v1/embeddings"
    embedding_model: str = "openai/text-embedding-3-small"
    embedding_api_key: str = ""
    embedding_dimensions: int = 1536
    embedding_timeout_seconds: float = Field(default=10.0, gt=0)
    memory_recall_limit: int = Field(default=5, ge=0, le=20)
    # Cosine distance above which a vector match is considered unrelated.
    memory_recall_max_distance: float = Field(default=0.75, gt=0, le=2)
    max_memories_per_user: int = Field(default=2000, gt=0)

    # Memory intelligence and knowledge graph (app/services/memory_*,
    # app/services/knowledge_graph_service.py). All graph traversals are
    # bounded; these are the ceilings.
    memory_short_term_ttl_hours: int = Field(default=72, ge=1, le=24 * 365)
    memory_dedupe_distance: float = Field(default=0.06, gt=0, le=0.5)
    memory_conflict_distance: float = Field(default=0.35, gt=0, le=1)
    memory_extraction_max_items: int = Field(default=12, ge=1, le=50)
    memory_extraction_input_chars: int = Field(default=12_000, ge=500, le=100_000)
    memory_extraction_max_tokens: int = Field(default=1500, ge=200, le=8000)
    memory_versions_kept: int = Field(default=50, ge=1, le=1000)
    memory_consolidation_scan_limit: int = Field(default=400, ge=10, le=5000)
    max_entities_per_user: int = Field(default=5000, gt=0)
    max_relations_per_user: int = Field(default=20000, gt=0)
    graph_max_depth: int = Field(default=3, ge=1, le=6)
    graph_max_nodes: int = Field(default=150, ge=10, le=1000)
    memory_job_timeout_seconds: float = Field(default=300.0, gt=0)

    # ------------------------------------------------------------------
    # Background jobs (file processing, workflow runs, evaluation runs).
    job_heartbeat_interval_seconds: float = Field(default=15.0, gt=0)
    job_stale_after_seconds: float = Field(default=180.0, gt=0)
    job_recovery_interval_seconds: float = Field(default=60.0, gt=0)
    # Resumable jobs (workflow runs) whose worker died are re-queued by the
    # reaper instead of failed, until this many attempts have been started.
    job_max_attempts: int = Field(default=3, ge=1, le=10)

    # Workflows
    workflow_max_steps: int = Field(default=12, gt=0, le=50)
    workflow_run_timeout_seconds: float = Field(default=900.0, gt=0)
    # Unattended runs: "ask" notifies the owner and waits up to
    # APPROVAL_TIMEOUT_SECONDS for a decision on each approval-gated tool
    # call (no answer = denied); "deny" refuses such calls outright.
    workflow_approval_mode: Literal["ask", "deny"] = "ask"
    # Cap on approval requests per run, so a looping step cannot spam the
    # owner or stall a run request after request.
    workflow_max_approvals_per_run: int = Field(default=5, ge=0, le=50)
    workflow_max_parallel_steps: int = Field(default=3, gt=0, le=8)
    # A step that was mid-execution when its worker died is re-run on
    # recovery (at-least-once); after this many interruptions it is failed
    # instead, so one step that crashes workers cannot loop forever.
    workflow_step_max_recoveries: int = Field(default=2, ge=0, le=10)
    # How long a per-step human approval (requires_approval) stays decidable.
    workflow_step_approval_ttl_seconds: int = Field(default=86_400, ge=60, le=2_592_000)
    workflow_scheduler_interval_seconds: float = Field(default=60.0, gt=0)
    rate_limit_workflow_run_per_minute: int = 10

    # ------------------------------------------------------------------
    # Multimodal (app/clients/media, app/media, app/services/media_service.py).
    # Every provider is an OpenAI-compatible HTTP endpoint chosen by
    # configuration; an empty API key disables that capability (the API
    # reports it through /api/v1/media/capabilities, never a fake result).
    # Speech-to-text: multipart POST, verbose_json response (OpenAI, Groq, ...).
    stt_base_url: str = "https://api.openai.com/v1/audio/transcriptions"
    stt_model: str = "whisper-1"
    stt_api_key: str = ""
    # Text-to-speech: JSON POST returning audio bytes.
    tts_base_url: str = "https://api.openai.com/v1/audio/speech"
    tts_model: str = "tts-1"
    tts_voice: str = "alloy"
    tts_api_key: str = ""
    # Vision: an OpenAI-compatible chat-completions endpoint that accepts
    # image_url parts. Empty URL / key reuse the OpenRouter ones; an empty
    # model disables vision.
    vision_model: str = "openai/gpt-4o-mini"
    vision_base_url: str = ""
    vision_api_key: str = ""
    media_provider_timeout_seconds: float = Field(default=120.0, gt=0)
    # Size / duration limits. Images use max_upload_bytes.
    media_max_upload_bytes: int = Field(default=100_000_000, gt=0)
    media_max_audio_seconds: int = Field(default=3600, gt=0)
    media_max_video_seconds: int = Field(default=1800, gt=0)
    media_max_voice_clip_bytes: int = Field(default=5_000_000, gt=0)
    media_max_voice_clip_seconds: int = Field(default=120, gt=0)
    media_max_tts_chars: int = Field(default=4000, gt=0)
    media_video_max_frames: int = Field(default=12, ge=1, le=40)
    # Per-user usage limit: media files accepted in any rolling 24 hours.
    media_daily_file_limit: int = Field(default=30, gt=0)
    rate_limit_voice_per_minute: int = 20
    # Isolation of ffmpeg/ffprobe (own session, cleared env, rlimits).
    media_ffmpeg_timeout_seconds: float = Field(default=120.0, gt=0)
    media_ffmpeg_memory_bytes: int = Field(default=2_000_000_000, gt=0)
    media_processing_timeout_seconds: float = Field(default=900.0, gt=0)

    # Proactive intelligence: how often Beat wakes the monitor / goal dispatcher.
    proactive_dispatch_interval_seconds: float = Field(default=60.0, gt=0)

    # Autonomous goal runs (planner -> delegated steps -> critic reviews).
    # Defaults apply when a request omits a budget field; the ceilings are
    # hard limits no request can exceed. Duration is additionally bounded
    # by WORKFLOW_RUN_TIMEOUT_SECONDS (the job's own timeout).
    goal_default_max_tokens: int = Field(default=200_000, ge=1000)
    goal_max_tokens: int = Field(default=1_000_000, ge=1000)
    goal_default_max_revisions: int = Field(default=1, ge=0, le=3)
    goal_max_active_runs_per_user: int = Field(default=2, ge=1, le=20)
    # Unfinished goal runs per user including parked (planned/paused) ones.
    goal_max_live_runs_per_user: int = Field(default=10, ge=1, le=100)
    goal_project_memory_limit: int = Field(default=6, ge=0, le=20)
    # Plan approval: a new goal run stops at ``planned`` for the owner's
    # review unless the request opts out. The approval (a tool_approvals
    # row) expires after GOAL_PLAN_APPROVAL_TTL_SECONDS; editing the plan
    # re-issues it.
    goal_require_plan_approval: bool = True
    goal_plan_approval_ttl_seconds: int = Field(default=86_400, ge=60, le=2_592_000)
    # Cost ceilings (USD, needs MODEL_PRICING; an unpriced model counts 0).
    goal_default_max_cost_usd: float | None = Field(default=None, gt=0)
    goal_max_cost_usd: float = Field(default=50.0, gt=0)
    # Planner model (default: the medium-complexity model).
    goal_planner_model: str | None = None
    # Independent critic. GOAL_CRITIC_MODEL selects the model; setting
    # GOAL_CRITIC_BASE_URL (+ GOAL_CRITIC_API_KEY) points the critic at a
    # different OpenAI-compatible provider than the executors. If the
    # critic provider is unavailable the review falls back to
    # GOAL_CRITIC_FALLBACK_MODEL on the primary provider (or, with none
    # configured, to the platform's default model), and only then is skipped.
    goal_critic_model: str | None = None
    goal_critic_base_url: str | None = None
    goal_critic_api_key: str | None = None
    goal_critic_fallback_model: str | None = None
    # Agent a failed step is re-delegated to (once) for a goal run.
    goal_fallback_agent_id: str = "general_agent"

    # Phase 16 -- advanced autonomy. Every loop, token and concurrency
    # figure below is a hard bound.
    # Adaptive model routing (task type, quality, latency, availability,
    # cost). With one configured model it is a no-op by construction.
    model_routing_enabled: bool = True
    # Evidence-based final verification of a goal run's output against the
    # goal's requirements, with up to N remediation rounds before the run
    # is failed with an explicit report.
    goal_verification_enabled: bool = True
    goal_verification_max_rounds: int = Field(default=1, ge=0, le=2)
    # Token cap for the context assembled for one step (preamble, memory,
    # upstream outputs); over-long sections are compressed, not dropped.
    goal_step_context_max_tokens: int = Field(default=12_000, ge=1000, le=200_000)
    # Cross-project knowledge retrieval: how many related-project memories
    # a goal run may recall, and the minimum fused relevance they need.
    goal_cross_project_memory_limit: int = Field(default=3, ge=0, le=10)
    # Autonomous projects (long-running, milestone based).
    autonomy_max_milestones: int = Field(default=12, ge=1, le=50)
    autonomy_max_active_projects_per_user: int = Field(default=3, ge=1, le=20)
    autonomy_max_parallel_milestones: int = Field(default=2, ge=1, le=5)
    autonomy_max_milestone_attempts: int = Field(default=2, ge=1, le=5)
    autonomy_reconcile_interval_seconds: float = Field(default=60.0, gt=0)

    @model_validator(mode="after")
    def _critic_provider_is_complete(self) -> "Settings":
        # The primary provider's key must never be sent to a different
        # endpoint, so a separate critic endpoint needs its own key.
        if self.goal_critic_base_url and not self.goal_critic_api_key:
            raise ValueError("GOAL_CRITIC_BASE_URL requires GOAL_CRITIC_API_KEY")
        if self.goal_critic_api_key and not self.goal_critic_base_url:
            raise ValueError("GOAL_CRITIC_API_KEY requires GOAL_CRITIC_BASE_URL")
        return self

    # ------------------------------------------------------------------
    # Research Lab (app/services/research_service.py, app/tools/web_search_tool.py).
    # Web search needs an operator-configured provider; without one the
    # web_search tool reports "not configured" and a research run is
    # refused up front -- results are never invented.
    #   searxng: a self-hosted SearXNG instance (JSON format enabled)
    #   brave:   Brave Search API (needs RESEARCH_SEARCH_API_KEY)
    research_search_provider: str = Field(default="", pattern=r"^(|searxng|brave)$")
    research_search_url: str | None = None  # SearXNG base URL (operator-trusted)
    research_search_api_key: str | None = None
    research_search_timeout_seconds: float = Field(default=4.0, gt=0, le=5)
    research_search_max_results: int = Field(default=8, ge=1, le=20)
    research_read_max_chars: int = Field(default=12_000, ge=1000, le=50_000)
    # Library caps (per research) and stored text per source.
    research_max_sources: int = Field(default=120, ge=10, le=1000)
    research_source_content_chars: int = Field(default=20_000, ge=1000, le=100_000)
    # A time-sensitive claim whose newest supporting source is older than
    # this is reported as outdated.
    research_outdated_after_days: int = Field(default=730, ge=30, le=7300)
    research_max_subquestions: int = Field(default=6, ge=2, le=10)
    research_max_active_per_user: int = Field(default=3, ge=1, le=20)
    research_analyst_model: str | None = None

    @model_validator(mode="after")
    def _research_search_is_complete(self) -> "Settings":
        if self.research_search_provider == "searxng" and not self.research_search_url:
            raise ValueError("RESEARCH_SEARCH_PROVIDER=searxng requires RESEARCH_SEARCH_URL")
        if self.research_search_provider == "brave" and not self.research_search_api_key:
            raise ValueError("RESEARCH_SEARCH_PROVIDER=brave requires RESEARCH_SEARCH_API_KEY")
        return self

    # ------------------------------------------------------------------
    # AI Coding Environment (app/services/code_*.py, app/code/, app/tools/code_tools.py).
    # Repositories are cloned (https only, allow-listed hosts) into isolated
    # directories under code_workspace_root -- a volume shared by the API and
    # worker containers -- one main checkout per code project plus one git
    # worktree per coding task. Provider tokens are stored encrypted
    # (CODE_TOKEN_ENCRYPTION_KEY, or derived from APP_SECRET_KEY).
    code_workspace_root: str = "/var/lib/ai-agent/code"
    # "host=provider" pairs: the only git hosts that can be cloned or pushed to.
    code_git_hosts: str = "github.com=github,gitlab.com=gitlab"
    code_token_encryption_key: str | None = None
    # Fernet key for marketplace integration credentials; derived from
    # APP_SECRET_KEY (distinct purpose label) when unset.
    marketplace_encryption_key: str | None = None
    code_clone_timeout_seconds: float = Field(default=300.0, gt=0, le=1800)
    code_git_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    code_clone_depth: int = Field(default=50, ge=1, le=1000)
    code_max_repo_mb: int = Field(default=500, ge=10, le=5000)
    code_max_file_bytes: int = Field(default=400_000, ge=10_000, le=5_000_000)
    code_max_indexed_files: int = Field(default=4000, ge=100, le=50_000)
    code_index_timeout_seconds: float = Field(default=600.0, gt=0)
    code_max_projects_per_user: int = Field(default=10, ge=1, le=100)
    code_max_connections_per_user: int = Field(default=5, ge=1, le=20)
    code_max_active_tasks_per_user: int = Field(default=3, ge=1, le=20)
    code_max_diff_bytes: int = Field(default=1_000_000, ge=10_000, le=10_000_000)
    code_sandbox_snapshot_bytes: int = Field(default=3_000_000, ge=10_000, le=10_000_000)
    code_sandbox_snapshot_files: int = Field(default=1500, ge=10, le=10_000)
    code_run_timeout_seconds: int = Field(default=60, ge=1, le=300)
    code_run_wait_seconds: float = Field(default=120.0, gt=0, le=600)
    code_review_model: str | None = None
    # Identity on commits made through the platform (never the user's own email).
    code_commit_author_name: str = "AI Agent Platform"
    code_commit_author_email: str = "noreply@ai-agent-platform.invalid"
    # Chunks embedded per index run (needs the embedding provider; the rest
    # stay searchable by full-text search).
    code_max_embedded_chunks: int = Field(default=1500, ge=0, le=20_000)

    # --- Computer Use & Browser Automation (Phase 7) ---------------------------------
    # Fail closed: nothing runs until an operator enables the feature AND names
    # the egress network the browser containers join (a Docker network that
    # blocks private/link-local ranges at the host firewall; the in-container
    # filtering proxy enforces the same rule independently).
    browser_enabled: bool = False
    browser_image: str = "mcr.microsoft.com/playwright/python:v1.49.0-noble"
    browser_python_path: str = "/usr/bin/python3"
    browser_network: str = ""
    # Docker's own default AppArmor profile unless the operator installs a
    # dedicated one (host change: needs explicit approval, see CLAUDE.md Sec. 17).
    browser_apparmor_profile: str = "docker-default"
    browser_seccomp_profile: str = ""  # empty = Docker's default seccomp profile
    browser_memory_mb: int = Field(default=1024, ge=256, le=4096)
    browser_cpus: float = Field(default=1.0, gt=0, le=4)
    browser_timeout_seconds: int = Field(default=60, ge=10, le=300)
    browser_wait_seconds: float = Field(default=150.0, gt=0, le=600)
    # Bound on one owner-requested reconciliation of an uncertain tool
    # operation (POST /api/v1/tool-operations/{id}/reconcile), which asks
    # the external system what happened and never re-executes the call.
    tool_operation_reconcile_timeout_seconds: float = Field(default=15.0, gt=0, le=60)
    browser_allowed_domains: str = ""  # comma list; empty = any public host
    browser_blocked_domains: str = ""
    browser_allow_http: bool = False
    browser_max_steps: int = Field(default=8, ge=1, le=20)
    browser_max_sessions_per_user: int = Field(default=5, ge=1, le=50)
    browser_max_concurrent_per_user: int = Field(default=2, ge=1, le=10)
    browser_max_actions_per_session: int = Field(default=300, ge=1, le=5000)
    browser_session_ttl_hours: int = Field(default=24, ge=1, le=720)
    browser_screenshot_max_bytes: int = Field(default=600_000, ge=50_000, le=5_000_000)

    @property
    def browser_allowed_domain_list(self) -> list[str]:
        return [d.strip().lower() for d in self.browser_allowed_domains.split(",") if d.strip()]

    @property
    def browser_blocked_domain_list(self) -> list[str]:
        return [d.strip().lower() for d in self.browser_blocked_domains.split(",") if d.strip()]

    @property
    def code_hosts(self) -> dict[str, str]:
        hosts: dict[str, str] = {}
        for pair in self.code_git_hosts.split(","):
            host, _, provider = pair.strip().partition("=")
            if host and provider in ("github", "gitlab"):
                hosts[host.lower()] = provider
        return hosts

    # Evaluations
    evaluation_max_cases: int = Field(default=25, gt=0, le=100)
    evaluation_run_timeout_seconds: float = Field(default=900.0, gt=0)
    rate_limit_evaluation_run_per_minute: int = 5

    # Custom agents
    max_custom_agents_per_user: int = Field(default=50, gt=0)

    # ------------------------------------------------------------------
    # Prometheus scrape endpoint (GET /metrics). Disabled (404) while the
    # token is empty. When set, the scraper must send it as a bearer
    # token; it is compared in constant time.
    metrics_token: str = ""

    # Audit log retention is an operator decision; nothing is deleted
    # automatically. See DEPLOYMENT.md.

    def secret_key_ring(self) -> list[str]:
        """Current signing/derivation secret first, then rotation-window keys."""
        previous = [k.strip() for k in self.app_secret_key_previous.split(",") if k.strip()]
        return [self.app_secret_key, *[k for k in previous if k != self.app_secret_key]]

    @property
    def is_production(self) -> bool:
        # Every production safeguard (secret check, CORS wildcard ban, docs
        # disabled) keys off this one property, so a harmless-looking
        # "Production" / "PRODUCTION" / trailing space in .env must not
        # silently switch all of them off.
        return self.environment.strip().lower() == "production"

    @property
    def resolved_task_analysis_model(self) -> str:
        return self.task_analysis_model.strip() or self.model_for_low_complexity

    def model_pricing_map(self) -> dict[str, dict[str, Decimal]]:
        """model_id -> {"input_per_token": Decimal, "output_per_token":
        Decimal} in USD per token. Raises ValueError if MODEL_PRICING is
        malformed (get_settings() has already rejected that at startup)."""
        return parse_model_pricing(self.model_pricing)

    def model_pricing_for(self, model_id: str) -> dict[str, Decimal] | None:
        """Pricing for one model, or None when it is not configured.
        None means "unknown price", which is not the same as free."""
        return self.model_pricing_map().get(model_id)


    def model_fallback_map(self) -> dict[str, list[str]]:
        return parse_model_fallbacks(self.model_fallbacks)

    def fallbacks_for(self, model_id: str) -> list[str]:
        """Ordered fallback models for ``model_id`` (never including it)."""
        mapping = self.model_fallback_map()
        chain = mapping.get(model_id, mapping.get("*", []))
        return [m for m in chain if m != model_id]

    @property
    def stt_enabled(self) -> bool:
        return bool(self.stt_api_key)

    @property
    def tts_enabled(self) -> bool:
        return bool(self.tts_api_key)

    @property
    def vision_enabled(self) -> bool:
        return bool(self.vision_model)

    @property
    def resolved_embedding_api_key(self) -> str:
        return self.embedding_api_key or self.openrouter_api_key

    @property
    def groq_model_ids(self) -> list[str]:
        """Selectable Groq model ids ("groq/<name>"); empty without a key."""
        if not self.groq_api_key:
            return []
        return [f"groq/{m.strip()}" for m in self.groq_models.split(",") if m.strip()]


_PRICING_KEYS = ("input_per_token", "output_per_token")


def parse_model_pricing(raw: str) -> dict[str, dict[str, Decimal]]:
    """Strictly parses the MODEL_PRICING JSON.

    Numbers are read as Decimal straight from the JSON text, so a price
    such as 0.0000002574 is never rounded through a binary float. Error
    messages name the offending model id/key but never echo values.
    """
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw, parse_float=Decimal, parse_int=Decimal)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise ValueError("MODEL_PRICING is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("MODEL_PRICING must be a JSON object keyed by model id")

    pricing: dict[str, dict[str, Decimal]] = {}
    for model_id, entry in data.items():
        if not model_id.strip():
            raise ValueError("MODEL_PRICING contains an empty model id")
        if not isinstance(entry, dict):
            raise ValueError(f"MODEL_PRICING[{model_id!r}] must be a JSON object")
        prices: dict[str, Decimal] = {}
        for key in _PRICING_KEYS:
            value = entry.get(key)
            if isinstance(value, bool) or not isinstance(value, Decimal):
                raise ValueError(
                    f"MODEL_PRICING[{model_id!r}].{key} is required and must be a number"
                )
            if not math.isfinite(value) or value < 0:
                raise ValueError(
                    f"MODEL_PRICING[{model_id!r}].{key} must be a finite number >= 0"
                )
            prices[key] = value
        pricing[model_id] = prices
    return pricing


_MAX_FALLBACKS_PER_MODEL = 5


def parse_model_fallbacks(raw: str) -> dict[str, list[str]]:
    """Strictly parses MODEL_FALLBACKS: a JSON object of model id (or
    "*") -> list of distinct, non-empty model ids."""
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise ValueError("MODEL_FALLBACKS is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("MODEL_FALLBACKS must be a JSON object keyed by model id")
    parsed: dict[str, list[str]] = {}
    for model_id, chain in data.items():
        if not model_id.strip():
            raise ValueError("MODEL_FALLBACKS contains an empty model id")
        if not isinstance(chain, list) or not all(
            isinstance(m, str) and m.strip() for m in chain
        ):
            raise ValueError(
                f"MODEL_FALLBACKS[{model_id!r}] must be a list of non-empty model ids"
            )
        if len(chain) > _MAX_FALLBACKS_PER_MODEL or len(set(chain)) != len(chain):
            raise ValueError(
                f"MODEL_FALLBACKS[{model_id!r}] must list at most "
                f"{_MAX_FALLBACKS_PER_MODEL} distinct models"
            )
        parsed[model_id] = [m.strip() for m in chain]
    return parsed


def ensure_valid_runtime_config(settings: Settings) -> None:
    """Startup checks that apply in every environment. Like
    ensure_safe_for_production below, a plain function rather than a
    pydantic validator so a failure never prints the Settings object."""
    try:
        parse_model_pricing(settings.model_pricing)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None

    try:
        parse_model_fallbacks(settings.model_fallbacks)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None

    from app.domain.memory.models import EMBEDDING_DIMENSIONS

    if settings.embedding_dimensions != EMBEDDING_DIMENSIONS:
        raise RuntimeError(
            f"EMBEDDING_DIMENSIONS must be {EMBEDDING_DIMENSIONS}: it is the width of the "
            "memories.embedding column. Changing it requires a schema migration."
        )

    if settings.approval_timeout_seconds >= settings.chat_execution_timeout_seconds:
        raise RuntimeError(
            "APPROVAL_TIMEOUT_SECONDS must be smaller than CHAT_EXECUTION_TIMEOUT_SECONDS, "
            "otherwise an execution waiting for approval always hits its deadline."
        )

    if (
        settings.workflow_approval_mode == "ask"
        and settings.approval_timeout_seconds >= settings.workflow_run_timeout_seconds
    ):
        raise RuntimeError(
            "APPROVAL_TIMEOUT_SECONDS must be smaller than WORKFLOW_RUN_TIMEOUT_SECONDS "
            "(or set WORKFLOW_APPROVAL_MODE=deny), otherwise a run waiting for approval "
            "always hits its deadline."
        )

    if settings.billing_provider not in ("disabled", "test", "stripe"):
        raise RuntimeError("BILLING_PROVIDER must be one of: disabled, test, stripe")
    if settings.billing_provider == "test" and settings.is_production:
        raise RuntimeError("BILLING_PROVIDER=test is not allowed when ENVIRONMENT=production")
    if settings.billing_provider == "stripe":
        if not settings.stripe_secret_key or not settings.stripe_webhook_secret:
            raise RuntimeError(
                "STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET are required when BILLING_PROVIDER=stripe"
            )
        if settings.stripe_secret_key.startswith("sk_live_") and not settings.billing_allow_live:
            raise RuntimeError(
                "A live Stripe key is configured but BILLING_ALLOW_LIVE is not true; "
                "refusing to start so no real charge can be initiated unintentionally"
            )

    if not settings.file_storage_root.startswith("/"):
        raise RuntimeError("FILE_STORAGE_ROOT must be an absolute path")

    if settings.file_storage_backend == "s3":
        if not settings.s3_bucket.strip():
            raise RuntimeError("S3_BUCKET is required when FILE_STORAGE_BACKEND=s3")
        if bool(settings.s3_access_key_id) != bool(settings.s3_secret_access_key):
            raise RuntimeError(
                "S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY must be set together "
                "(or both left empty to use the AWS credential chain)"
            )
        if settings.s3_endpoint_url and not settings.s3_access_key_id:
            raise RuntimeError(
                "S3_ENDPOINT_URL (a non-AWS store) requires S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY"
            )
        if settings.s3_key_prefix.startswith("/") or ".." in settings.s3_key_prefix.split("/"):
            raise RuntimeError("S3_KEY_PREFIX must be relative and must not contain '..'")
        if (
            settings.is_production
            and not settings.s3_allow_insecure_endpoint
            and settings.s3_endpoint_url
            and not settings.s3_endpoint_url.lower().startswith("https://")
        ):
            raise RuntimeError(
                "S3_ENDPOINT_URL must use https:// in production: object data and "
                "credentials would otherwise cross the network in clear text "
                "(set S3_ALLOW_INSECURE_ENDPOINT=true only for a private network)"
            )

    if settings.execution_stale_after_seconds < 3 * settings.execution_heartbeat_interval_seconds:
        raise RuntimeError(
            "EXECUTION_STALE_AFTER_SECONDS must be at least 3x "
            "EXECUTION_HEARTBEAT_INTERVAL_SECONDS, otherwise a live execution "
            "can be mistaken for an abandoned one."
        )


_MIN_PRODUCTION_SECRET_LENGTH = 32
_PLACEHOLDER_SECRET_PREFIX = "changeme"  # the value shipped in .env.example


def ensure_safe_for_production(settings: Settings) -> None:
    """Refuses to start a production process with a guessable JWT secret.

    app_secret_key signs every access token. The .env.example placeholder is
    public, and a short secret is brute-forceable offline from any single
    captured token; either one lets an attacker forge a token for any user.

    Implemented as a plain check rather than a pydantic validator on purpose:
    pydantic's validation-error output echoes the offending input, and for a
    model-level validator that input is the whole Settings object -- which
    would print DATABASE_URL and API keys into logs. This message carries no
    values. Called from get_settings(), so the API, the Celery worker and
    Alembic all enforce it.
    """
    if not settings.is_production:
        return
    secret = settings.app_secret_key
    if len(secret) < _MIN_PRODUCTION_SECRET_LENGTH or secret.lower().startswith(
        _PLACEHOLDER_SECRET_PREFIX
    ):
        raise RuntimeError(
            "APP_SECRET_KEY is not acceptable for ENVIRONMENT=production: it must be a "
            f"random secret of at least {_MIN_PRODUCTION_SECRET_LENGTH} characters and "
            "must not be the .env.example placeholder. Generate one with: "
            'python -c "import secrets; print(secrets.token_urlsafe(48))"'
        )

    for old in settings.secret_key_ring()[1:]:
        if len(old) < _MIN_PRODUCTION_SECRET_LENGTH:
            raise RuntimeError("Every APP_SECRET_KEY_PREVIOUS entry must be at least "
                               f"{_MIN_PRODUCTION_SECRET_LENGTH} characters in production.")
    if settings.alert_webhook_url and not settings.alert_webhook_url.lower().startswith("https://"):
        raise RuntimeError("ALERT_WEBHOOK_URL must use https:// in production.")
    if settings.alert_webhook_url and len(settings.alert_webhook_secret) < 24:
        raise RuntimeError("ALERT_WEBHOOK_SECRET (>= 24 characters) is required when ALERT_WEBHOOK_URL is set.")

    if settings.metrics_token and len(settings.metrics_token) < 24:
        raise RuntimeError(
            "METRICS_TOKEN must be at least 24 characters in production "
            "(or empty to disable the /metrics endpoint)."
        )

    # Production requires explicit trusted hosts configuration
    if not settings.trusted_hosts.strip():
        raise RuntimeError(
            "TRUSTED_HOSTS must be set in production. Provide a comma-separated list "
            "of allowed hostnames/IPs (e.g., 'api.example.com,www.example.com')."
        )

    # Production requires explicit proxy trusted IPs if behind a reverse proxy
    if settings.proxy_trusted_ips.strip():
        # Validate CIDR format
        import ipaddress
        for cidr in settings.proxy_trusted_ips.split(","):
            cidr = cidr.strip()
            if cidr:
                try:
                    ipaddress.ip_network(cidr, strict=False)
                except ValueError:
                    raise RuntimeError(
                        f"Invalid CIDR in PROXY_TRUSTED_IPS: '{cidr}'. "
                        "Use format like '10.0.0.0/8' or '192.168.1.0/24'."
                    )
    else:
        # Warn but don't fail - some deployments may not use a reverse proxy
        pass


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    ensure_valid_runtime_config(settings)
    ensure_safe_for_production(settings)
    return settings
