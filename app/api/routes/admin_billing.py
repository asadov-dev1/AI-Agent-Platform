"""Administrator billing controls (plans, subscriptions, refunds, events,
audit history). Platform permissions admin:billing:read / :write; an API
key never carries platform permissions."""
from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import require_permission
from app.core.permissions import Permission
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.audit_repository import AuditLogRepository
from app.repositories.billing_repository import BillingRepository
from app.schemas.admin import AuditLogResponse
from app.schemas.billing import (
    AdjustmentResponse, AdminAccountResponse, AdminCancelRequest, BillingEventResponse, GrantSubscriptionRequest,
    CommissionSummaryResponse, ManualAdjustmentRequest, PaymentResponse, PlanResponse, PlanUpdateRequest, RefundRequest,
)
from app.services.billing_admin_service import BillingAdminService

router = APIRouter(prefix="/api/v1/admin/billing", tags=["billing-admin"])
_read = Depends(require_permission(Permission.admin_billing_read))
_write = Depends(require_permission(Permission.admin_billing_write))


@router.get("/plans", response_model=list[PlanResponse])
async def plans(_a: User = _read, session: AsyncSession = Depends(get_db_session)):
    return [PlanResponse.model_validate(p) for p in await BillingRepository(session).list_plans(active_only=False)]


@router.patch("/plans/{plan_id}", response_model=PlanResponse)
async def update_plan(plan_id: int, body: PlanUpdateRequest, request: Request, admin: User = _write,
                      session: AsyncSession = Depends(get_db_session)):
    plan = await BillingAdminService(session).update_plan(plan_id, admin, body.model_dump(exclude_unset=True), request)
    await session.commit()
    return PlanResponse.model_validate(plan)


@router.get("/accounts", response_model=list[AdminAccountResponse])
async def accounts(before_id: int | None = Query(default=None, ge=1), limit: int = Query(default=50, ge=1, le=200),
                   _a: User = _read, session: AsyncSession = Depends(get_db_session)):
    return await BillingAdminService(session).list_accounts(before_id, limit)


@router.post("/subscriptions", status_code=status.HTTP_201_CREATED)
async def grant(body: GrantSubscriptionRequest, request: Request, admin: User = _write,
                session: AsyncSession = Depends(get_db_session)):
    sub = await BillingAdminService(session).grant_subscription(
        admin, user_id=body.user_id, organization_id=body.organization_id, plan_key=body.plan_key,
        interval=body.interval, seats=body.seats, period_end=body.period_end, reason=body.reason, request=request)
    await session.commit()
    return {"subscription_id": sub.id, "status": sub.status}


@router.post("/accounts/{account_id}/cancel")
async def cancel(account_id: int, body: AdminCancelRequest, request: Request, admin: User = _write,
                 session: AsyncSession = Depends(get_db_session)):
    sub = await BillingAdminService(session).cancel_subscription(admin, account_id, body.immediately, body.reason, request)
    await session.commit()
    return {"subscription_id": sub.id, "status": sub.status, "cancel_at_period_end": sub.cancel_at_period_end}


@router.post("/accounts/{account_id}/reconcile")
async def reconcile(account_id: int, request: Request, admin: User = _write, session: AsyncSession = Depends(get_db_session)):
    sub = await BillingAdminService(session).reconcile(admin, account_id, request)
    await session.commit()
    return {"subscription_id": sub.id if sub else None, "status": sub.status if sub else None}


@router.get("/accounts/{account_id}/payments", response_model=list[PaymentResponse])
async def account_payments(account_id: int, before_id: int | None = Query(default=None, ge=1),
                           limit: int = Query(default=50, ge=1, le=200), _a: User = _read,
                           session: AsyncSession = Depends(get_db_session)):
    return [PaymentResponse.model_validate(p) for p in await BillingRepository(session).payments(account_id, before_id, limit)]


@router.get("/accounts/{account_id}/adjustments", response_model=list[AdjustmentResponse])
async def account_adjustments(account_id: int, _a: User = _read, session: AsyncSession = Depends(get_db_session)):
    return [AdjustmentResponse.model_validate(a) for a in await BillingRepository(session).adjustments(account_id)]


@router.post("/accounts/{account_id}/adjustments", response_model=AdjustmentResponse,
             status_code=status.HTTP_201_CREATED)
async def create_account_adjustment(
    account_id: int, body: ManualAdjustmentRequest, request: Request,
    idempotency_key: str = Header(min_length=8, max_length=64, alias="Idempotency-Key"),
    admin: User = _write, session: AsyncSession = Depends(get_db_session),
):
    """Record a manual credit or adjustment on the account's ledger.

    Requires an Idempotency-Key header: an identical retry returns the
    original entry instead of recording it twice."""
    adjustment = await BillingAdminService(session).record_adjustment(
        admin, account_id, body.kind, body.amount_cents, body.reason,
        f"adj:{account_id}:{idempotency_key}", request,
    )
    await session.commit()
    return AdjustmentResponse.model_validate(adjustment)


@router.post("/payments/{payment_id}/refund", response_model=AdjustmentResponse, status_code=status.HTTP_201_CREATED)
async def refund(payment_id: int, body: RefundRequest, request: Request,
                 idempotency_key: str = Header(min_length=8, max_length=64, alias="Idempotency-Key"),
                 admin: User = _write, session: AsyncSession = Depends(get_db_session)):
    """Requires an Idempotency-Key header: a retried request returns the
    original refund instead of refunding twice."""
    adjustment = await BillingAdminService(session).refund(
        admin, payment_id, body.amount_cents, body.reason, f"{payment_id}:{idempotency_key}", request)
    await session.commit()
    return AdjustmentResponse.model_validate(adjustment)


@router.get("/events", response_model=list[BillingEventResponse])
async def events(event_status: str | None = Query(default=None, alias="status", pattern="^(received|processed|failed|ignored|dead)$"),
                 before_id: int | None = Query(default=None, ge=1), limit: int = Query(default=50, ge=1, le=200),
                 _a: User = _read, session: AsyncSession = Depends(get_db_session)):
    return [BillingEventResponse.model_validate(e) for e in await BillingAdminService(session).list_events(event_status, before_id, limit)]


@router.post("/events/{event_id}/requeue", response_model=BillingEventResponse)
async def requeue(event_id: int, request: Request, admin: User = _write, session: AsyncSession = Depends(get_db_session)):
    event = await BillingAdminService(session).requeue_event(admin, event_id, request)
    await session.commit()
    return BillingEventResponse.model_validate(event)


@router.get("/audit", response_model=list[AuditLogResponse])
async def billing_audit(before_id: int | None = Query(default=None, ge=1), limit: int = Query(default=50, ge=1, le=200),
                        _a: User = _read, session: AsyncSession = Depends(get_db_session)):
    """Billing audit history: every ``billing.*`` and ``marketplace.purchase_*`` action."""
    entries = await AuditLogRepository(session).list_page(before_id=before_id, limit=limit, action_prefix="billing.")
    return [AuditLogResponse.model_validate(e) for e in entries]


@router.get("/marketplace/commission", response_model=list[CommissionSummaryResponse])
async def marketplace_commission(_a: User = _read, session: AsyncSession = Depends(get_db_session)):
    """Platform commission retained on marketplace sales, per currency."""
    from app.services.marketplace_commerce_service import MarketplaceCommerceService

    return await MarketplaceCommerceService(session).commission_summary()
