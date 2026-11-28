"""Celery application definition.

This is the ONLY place Celery is configured. Task behavior (retries,
timeouts, acks, no result backend) is centralized here so individual
tasks don't each invent their own reliability settings.
"""
from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery("ai_agent_platform", broker=settings.celery_broker_url)

celery_app.conf.update(
    task_ignore_result=True,  # Postgres is the source of truth, not Redis.
    task_acks_late=True,  # A crashed worker's task is redelivered, not lost.
    worker_prefetch_multiplier=1,  # Don't hoard I/O-bound tasks on one worker.
    task_reject_on_worker_lost=True,
    task_soft_time_limit=settings.celery_task_soft_time_limit,
    task_time_limit=settings.celery_task_time_limit,
    broker_connection_retry_on_startup=True,
    task_default_queue="chat",
    # Queue isolation (see docs/OPERATIONS.md "Scaling"). With the defaults all
    # of these resolve to "chat" -- the single-queue layout every existing
    # deployment runs. docker-compose.prod.yml gives each class of work its own
    # queue and worker pool so a saturated chat queue cannot starve the outbox
    # dispatcher, billing retries or alert evaluation, and vice versa.
    task_routes={
        "app.workers.tasks.process_job": {"queue": settings.queue_jobs},
        "app.workers.tasks.process_sandbox": {"queue": "sandbox"},
        "app.workers.tasks.reap_orphan_sandboxes": {"queue": "sandbox"},
    },
    # The outbox is the durable hand-off between an API commit and
    # background execution. This periodic task is the ONLY component
    # that publishes outbox rows, which is why a dedicated Beat process
    # must run in every deployment (see docker-compose.yml ``beat``).
    beat_schedule={
        "dispatch-outbox": {
            "task": "app.workers.tasks.process_outbox",
            "schedule": settings.outbox_poll_interval_seconds,
            "kwargs": {"limit": settings.outbox_batch_size},
            "options": {"queue": settings.queue_control},
        },
        # Stale-execution reaper (app/workers/execution_recovery.py): the
        # only thing that can finish an execution whose worker died hard.
        # A tick that waited longer than two intervals in the queue is
        # dropped -- the next one does the same work, so ticks never pile
        # up behind a saturated or stopped worker.
        "recover-stale-executions": {
            "task": "app.workers.tasks.recover_stale_executions",
            "schedule": settings.execution_recovery_interval_seconds,
            "options": {
                "queue": settings.queue_control,
                "expires": settings.execution_recovery_interval_seconds * 2,
            },
        },
        # Execution-event compaction + archiving
        # (app/services/execution_event_retention.py). Bounded per tick and
        # resumable; stale ticks are dropped, the next does the same work.
        "retain-execution-events": {
            "task": "app.workers.tasks.retain_execution_events",
            "schedule": settings.execution_event_retention_interval_seconds,
            "options": {
                "queue": settings.queue_control,
                "expires": settings.execution_event_retention_interval_seconds * 2,
            },
        },
        # Stale background-job reaper (app/workers/jobs.py).
        "recover-stale-jobs": {
            "task": "app.workers.tasks.recover_stale_jobs",
            "schedule": settings.job_recovery_interval_seconds,
            "options": {
                "queue": settings.queue_control,
                "expires": settings.job_recovery_interval_seconds * 2,
            },
        },
        # Webhook delivery (app/services/webhook_service.py): sends due
        # deliveries; PostgreSQL is the queue, this only drives it.
        "dispatch-webhooks": {
            "task": "app.workers.tasks.dispatch_webhooks",
            "schedule": settings.webhook_dispatch_interval_seconds,
            "options": {"queue": settings.queue_control, "expires": 60},
        },
        "purge-webhook-deliveries": {
            "task": "app.workers.tasks.purge_webhook_deliveries",
            "schedule": 86400.0,
            "options": {"queue": settings.queue_control, "expires": 3600},
        },
        # Workflow scheduler (app/services/workflow_service.py): starts a
        # run for each enabled workflow whose next_run_at has passed.
        "dispatch-scheduled-workflows": {
            "task": "app.workers.tasks.dispatch_scheduled_workflows",
            "schedule": settings.workflow_scheduler_interval_seconds,
            "options": {
                "queue": settings.queue_control,
                "expires": settings.workflow_scheduler_interval_seconds * 2,
            },
        },
        # Proactive intelligence (app/services/proactive_service.py): due
        # monitor checks, recurring goals and held-notification release.
        "dispatch-proactive": {
            "task": "app.workers.tasks.dispatch_proactive",
            "schedule": settings.proactive_dispatch_interval_seconds,
            "options": {
                "queue": settings.queue_control,
                "expires": settings.proactive_dispatch_interval_seconds * 2,
            },
        },
        # Autonomous projects (app/services/autonomy_service.py): advance every
        # live project so a lost completion hook or a restart never strands one.
        "reconcile-autonomous-projects": {
            "task": "app.workers.tasks.reconcile_autonomous_projects",
            "schedule": settings.autonomy_reconcile_interval_seconds,
            "options": {
                "queue": settings.queue_control,
                "expires": settings.autonomy_reconcile_interval_seconds * 2,
            },
        },
        # Sync deletion tombstones older than the retention window.
        "purge-sync-tombstones": {
            "task": "app.workers.tasks.purge_sync_tombstones",
            "schedule": 6 * 3600,
            "options": {"queue": settings.queue_control, "expires": 12 * 3600},
        },
        # Marketplace integration health sweep (app/services/integration_service.py).
        "check-integration-health": {
            "task": "app.workers.tasks.check_integration_health",
            "schedule": settings.integration_health_interval_seconds,
            "options": {"queue": settings.queue_control, "expires": settings.integration_health_interval_seconds},
        },
        # Organization purge (app/services/organization_purge_service.py): resumes
        # and finishes purges of deleted organizations past their retention window.
        "purge-deleted-organizations": {
            "task": "app.workers.tasks.purge_deleted_organizations",
            "schedule": settings.org_purge_interval_seconds,
            "options": {"queue": settings.queue_control, "expires": settings.org_purge_interval_seconds},
        },
        # Billing (app/workers/billing_support.py): webhook retry sweep and
        # subscription maintenance. No-ops while BILLING_PROVIDER=disabled.
        "retry-billing-events": {
            "task": "app.workers.tasks.retry_billing_events",
            "schedule": 60,
            "options": {"queue": settings.queue_billing, "expires": 120},
        },
        "billing-maintenance": {
            "task": "app.workers.tasks.billing_maintenance",
            "schedule": 900,
            "options": {"queue": settings.queue_billing, "expires": 1800},
        },
        # Operations (app/workers/ops_support.py): alert evaluation and audit
        # sealing. Stale ticks are dropped; the next tick does the same work.
        "evaluate-alerts": {
            "task": "app.workers.tasks.evaluate_alerts",
            "schedule": settings.alert_evaluation_interval_seconds,
            "options": {"queue": settings.queue_control, "expires": settings.alert_evaluation_interval_seconds * 2},
        },
        "seal-audit-log": {
            "task": "app.workers.tasks.seal_audit_log",
            "schedule": 300.0,
            "options": {"queue": settings.queue_control, "expires": 600},
        },
        # Orphan sandbox reaper (app/workers/sandbox_reaper.py). Runs on the
        # ``sandbox`` queue because only the sandbox worker can reach Docker
        # and the workspace root. Stale ticks are dropped, as above.
        "reap-orphan-sandboxes": {
            "task": "app.workers.tasks.reap_orphan_sandboxes",
            "schedule": settings.sandbox_reaper_interval_seconds,
            "options": {
                "queue": "sandbox",
                "expires": settings.sandbox_reaper_interval_seconds * 2,
            },
        },
    },
    # Concurrency model -- see module docstring in async_bridge.py for
    # the full justification. These are the single source of truth;
    # the `celery -A ... worker` CLI flags should normally be left at
    # defaults so this config applies, but CAN be overridden per
    # deployment via --pool/--concurrency if a specific environment
    # needs to (e.g. a smaller container profile).
    worker_pool=settings.celery_worker_pool,
    worker_concurrency=settings.celery_worker_concurrency,
    worker_max_tasks_per_child=settings.celery_worker_max_tasks_per_child,
)

# Trace propagation, task metrics and worker liveness (signal handlers).
import app.workers.worker_ops  # noqa: E402,F401

# Ensures tasks module is registered when the worker starts.
celery_app.autodiscover_tasks(["app.workers"], related_name="tasks")
