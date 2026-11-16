"""Billing background work: webhook retry sweep and subscription maintenance.

* ``retry_billing_events``: re-runs stored webhook events that failed and
  are due (exponential backoff, bounded attempts, then parked as dead).
* ``billing_maintenance``: applies scheduled downgrades whose period ended
  and reconciles live provider subscriptions whose period ended without a
  renewal event (a missed webhook), by re-reading them from the provider.
Both are idempotent; overlapping runs are safe (row locks, SKIP LOCKED)."""
from datetime import datetime, timedelta, timezone

from app.billing.factory import get_provider
from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.repositories.billing_repository import BillingRepository
from app.services.billing_service import snapshot_of
from app.services.billing_state_service import BillingStateService
from app.services.billing_webhook_service import BillingWebhookService

logger = get_logger(__name__)
_STALE_AFTER = timedelta(hours=6)


async def retry_billing_events(limit: int = 50) -> int:
    settings = get_settings()
    if settings.billing_provider == "disabled":
        return 0
    async with new_worker_session_context() as session:
        return await BillingWebhookService(session, settings).process_due(limit)


async def billing_maintenance() -> dict[str, int]:
    settings = get_settings()
    result = {"downgrades_applied": 0, "reconciled": 0, "failed": 0}
    async with new_worker_session_context() as session:
        result["downgrades_applied"] = await BillingStateService(session, settings).apply_due_pending_changes()
        await session.commit()
    if settings.billing_provider == "disabled":
        return result
    async with new_worker_session_context() as session:
        stale = await BillingRepository(session).stale_provider_subscriptions(datetime.now(timezone.utc) - _STALE_AFTER)
        ids = [s.id for s in stale]
    for sub_id in ids:
        async with new_worker_session_context() as session:
            repo = BillingRepository(session)
            sub = await repo.subscription_by_id(sub_id)
            try:
                account = await repo.account_by_id(sub.account_id)
                provider = get_provider(settings)
                plan = await repo.plan_by_id(sub.plan_id)
                local = snapshot_of(sub, account, (plan.provider_price_ids or {}).get(sub.interval))
                snap = await provider.retrieve_subscription(subscription_id=sub.provider_subscription_id, local=local)
                await BillingStateService(session, settings).apply_subscription(
                    account, snap, provider.name, event_at=None, deleted=snap.status == "canceled")
                await session.commit()
                result["reconciled"] += 1
            except Exception as exc:  # noqa: BLE001 - one subscription failing must not stop the sweep
                await session.rollback()
                result["failed"] += 1
                logger.warning("billing_reconcile_failed", extra={"subscription_id": sub_id, "error": type(exc).__name__})
    return result
