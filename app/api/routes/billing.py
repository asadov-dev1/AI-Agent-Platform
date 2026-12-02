"""Billing API: plans, subscription lifecycle, usage, invoices, portal.

Individual billing lives under /api/v1/billing, organization billing
under /api/v1/organizations/{org_id}/billing -- same handlers, different
BillingOwner. API keys cannot reach any of it (not in the API-key
surface, app/core/api_scopes.py). The webhook route is unauthenticated by
design: authenticity is the provider signature over the raw body."""
import json

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import AuthorizationError, NotFoundError, PayloadTooLargeError
from app.core.org_permissions import OrgPermission
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.billing_repository import BillingRepository
from app.schemas.billing import (
    BillingOverviewResponse, BillingOwnerRequest, CancelRequest, ChangePlanRequest, CheckoutRequest,
    CheckoutResponse, InvoiceResponse, MeterLineResponse, PaymentResponse, PlanResponse,
    RevenueSummaryResponse, SubscriptionResponse, TestCompleteRequest, UrlResponse,
    MarketplacePurchaseResponse, MarketplaceSubscriptionResponse, PublisherSaleResponse,
    PublisherSubscriptionsResponse,
)
from app.services.billing_admin_service import BillingAdminService
from app.services.billing_invoice_render import render_invoice_html
from app.services.billing_service import BillingOwner, BillingService
from app.services.marketplace_commerce_service import MarketplaceCommerceService
from app.services.billing_test_mode import complete_test_checkout
from app.services.billing_webhook_service import BillingWebhookService
from app.services.organization_service import OrganizationService
from app.services.usage_meter_service import UsageMeterService

router = APIRouter(prefix="/api/v1/billing", tags=["billing"])
org_router = APIRouter(prefix="/api/v1/organizations/{org_id}/billing", tags=["billing"])
webhook_router = APIRouter(prefix="/api/v1/billing/webhooks", tags=["billing-webhooks"])
_settings = get_settings()
_write_limit = rate_limiter("billing_write", 20)


def _plan_response(plan, settings=_settings) -> PlanResponse:
    response = PlanResponse.model_validate(plan)
    has_price = settings.billing_provider == "test" or bool((plan.provider_price_ids or {}).get("month"))
    response.purchasable = bool(plan.self_serve and plan.is_active and settings.billing_provider != "disabled" and has_price)
    return response


def _sub_response(sub, plan_key: str, pending_key: str | None) -> SubscriptionResponse:
    response = SubscriptionResponse.model_validate({**{c.name: getattr(sub, c.name) for c in sub.__table__.columns},
                                                    "plan_key": plan_key})
    response.pending_plan_key = pending_key
    return response


async def _overview(session: AsyncSession, owner: BillingOwner) -> BillingOverviewResponse:
    from app.services.entitlement_service import EntitlementService

    data = await BillingService(session).overview(owner)
    effective, sub, account, pending = data["effective"], data["subscription"], data["account"], data["pending_plan"]
    repo = BillingRepository(session)
    sub_plan = await repo.plan_by_id(sub.plan_id) if sub else None
    meter = UsageMeterService(session)
    lines = await (meter.org_usage(owner.org_id, effective) if owner.is_org else meter.user_usage(owner.user_id, effective))
    return BillingOverviewResponse(
        plan=_plan_response(effective.plan) if effective.plan else None, source=effective.source,
        subscription=_sub_response(sub, sub_plan.key, pending.key if pending else None) if sub else None,
        seats_in_use=await EntitlementService(session).seats_in_use(owner.org_id) if owner.is_org else None,
        billing_owner_user_id=account.billing_owner_user_id if account else None,
        billing_email=account.billing_email if account else None, provider=_settings.billing_provider,
        usage=[MeterLineResponse(meter=l.meter, label=l.label, used=l.used, limit=l.limit, unit=l.unit,
                                 window=l.window, exceeded=l.exceeded) for l in lines])


async def _guard_owner(session: AsyncSession, owner: BillingOwner, user: User, request: Request, *, manage: bool) -> None:
    """Individual billing needs only the session; org billing needs the org
    permission, or being the account's designated billing owner (still an
    active member of the organization)."""
    if getattr(request.state, "api_key", None) is not None:
        raise AuthorizationError("API keys cannot manage billing")
    if not owner.is_org:
        return
    svc = OrganizationService(session)
    perm = OrgPermission.billing_manage if manage else OrgPermission.billing_read
    ctx = await svc.context(owner.org_id, user)  # 404 for non-members
    account = await BillingRepository(session).account_for_org(owner.org_id)
    if account is not None and account.billing_owner_user_id == user.id:
        return
    await svc.authorize(owner.org_id, user, perm, request)
    return ctx


# ----- handlers shared by both routers ----------------------------------------

async def _h_usage(session, owner):
    return (await _overview(session, owner)).usage


async def _h_checkout(session, owner, user, body: CheckoutRequest, request) -> CheckoutResponse:
    result = await BillingService(session).start_checkout(owner, user, body.plan_key, body.interval, body.seats, request)
    await session.commit()
    return CheckoutResponse(**result)


async def _h_change(session, owner, user, body: ChangePlanRequest, request):
    await BillingService(session).change_plan(owner, user, body.plan_key, body.interval, body.seats, request)
    await session.commit()
    return await _overview(session, owner)


async def _h_cancel(session, owner, user, body: CancelRequest, request):
    await BillingService(session).cancel(owner, user, immediately=body.immediately, request=request)
    await session.commit()
    return await _overview(session, owner)


async def _h_resume(session, owner, user, request):
    await BillingService(session).resume(owner, user, request)
    await session.commit()
    return await _overview(session, owner)


async def _h_invoices(session, owner, before_id, limit):
    account = await BillingService(session).account_for(owner)
    if account is None:
        return []
    return [InvoiceResponse.model_validate(i) for i in await BillingRepository(session).invoices(account.id, before_id, limit)]


async def _h_payments(session, owner, before_id, limit):
    account = await BillingService(session).account_for(owner)
    if account is None:
        return []
    return [PaymentResponse.model_validate(p) for p in await BillingRepository(session).payments(account.id, before_id, limit)]


async def _h_invoice_download(session, owner, invoice_id: int, fmt: str) -> Response:
    account = await BillingService(session).account_for(owner)
    invoice = await BillingRepository(session).invoice(account.id, invoice_id) if account else None
    if invoice is None:
        raise NotFoundError("Invoice not found")
    name = f"invoice-{invoice.number or invoice.id}".replace("/", "-")
    headers = {"Content-Disposition": f'attachment; filename="{name}.{"json" if fmt == "json" else "html"}"',
               "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'", "Cache-Control": "private, no-store"}
    if fmt == "json":
        body = InvoiceResponse.model_validate(invoice).model_dump_json()
        return Response(body, media_type="application/json", headers=headers)
    label = f"organization #{owner.org_id}" if owner.is_org else f"account #{owner.user_id}"
    return Response(render_invoice_html(invoice, label), media_type="text/html; charset=utf-8", headers=headers)


# ----- individual -----------------------------------------------------------------

@router.get("/plans", response_model=list[PlanResponse])
async def list_plans(_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return [_plan_response(p) for p in await BillingRepository(session).list_plans()]


@router.get("/overview", response_model=BillingOverviewResponse)
async def overview(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return await _overview(session, BillingOwner(user_id=user.id))


@router.get("/usage", response_model=list[MeterLineResponse])
async def usage(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return await _h_usage(session, BillingOwner(user_id=user.id))


@router.post("/checkout", response_model=CheckoutResponse, status_code=status.HTTP_201_CREATED)
async def checkout(body: CheckoutRequest, request: Request, user: User = Depends(get_current_user),
                   session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    return await _h_checkout(session, BillingOwner(user_id=user.id), user, body, request)


@router.post("/subscription/change", response_model=BillingOverviewResponse)
async def change(body: ChangePlanRequest, request: Request, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    return await _h_change(session, BillingOwner(user_id=user.id), user, body, request)


@router.post("/subscription/cancel", response_model=BillingOverviewResponse)
async def cancel(body: CancelRequest, request: Request, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    return await _h_cancel(session, BillingOwner(user_id=user.id), user, body, request)


@router.post("/subscription/resume", response_model=BillingOverviewResponse)
async def resume(request: Request, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    return await _h_resume(session, BillingOwner(user_id=user.id), user, request)


@router.post("/portal", response_model=UrlResponse)
async def portal(request: Request, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    return UrlResponse(url=await BillingService(session).portal_url(BillingOwner(user_id=user.id), user))


@router.get("/invoices", response_model=list[InvoiceResponse])
async def invoices(before_id: int | None = Query(default=None, ge=1), limit: int = Query(default=25, ge=1, le=100),
                   user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return await _h_invoices(session, BillingOwner(user_id=user.id), before_id, limit)


@router.get("/invoices/{invoice_id}/download")
async def invoice_download(invoice_id: int, format: str = Query(default="html", pattern="^(html|json)$"),
                           user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return await _h_invoice_download(session, BillingOwner(user_id=user.id), invoice_id, format)


@router.get("/payments", response_model=list[PaymentResponse])
async def payments(before_id: int | None = Query(default=None, ge=1), limit: int = Query(default=25, ge=1, le=100),
                   user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return await _h_payments(session, BillingOwner(user_id=user.id), before_id, limit)


@router.post("/marketplace/{listing_id}/checkout", response_model=CheckoutResponse, status_code=status.HTTP_201_CREATED)
async def marketplace_checkout(listing_id: int, request: Request, user: User = Depends(get_current_user),
                               session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    result = await BillingService(session).start_listing_checkout(user, listing_id, request)
    await session.commit()
    return CheckoutResponse(**result)


@router.get("/marketplace/purchases", response_model=list[MarketplacePurchaseResponse])
async def marketplace_purchases(before_id: int | None = Query(default=None, ge=1),
                                limit: int = Query(default=25, ge=1, le=100), user: User = Depends(get_current_user),
                                session: AsyncSession = Depends(get_db_session)):
    return await MarketplaceCommerceService(session).buyer_purchases(user.id, before_id, limit)


@router.get("/marketplace/purchases/{purchase_id}/receipt")
async def marketplace_purchase_receipt(purchase_id: int, user: User = Depends(get_current_user),
                                       session: AsyncSession = Depends(get_db_session)):
    number, html = await MarketplaceCommerceService(session).purchase_receipt_html(user.id, purchase_id)
    return Response(html, media_type="text/html; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="receipt-{number}.html"',
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'", "Cache-Control": "private, no-store"})


@router.get("/marketplace/subscriptions", response_model=list[MarketplaceSubscriptionResponse])
async def marketplace_subscriptions(user: User = Depends(get_current_user),
                                    session: AsyncSession = Depends(get_db_session)):
    return await MarketplaceCommerceService(session).buyer_subscriptions(user.id)


@router.get("/marketplace/subscriptions/{subscription_id}/invoices", response_model=list[InvoiceResponse])
async def marketplace_subscription_invoices(subscription_id: int, user: User = Depends(get_current_user),
                                            session: AsyncSession = Depends(get_db_session)):
    return await MarketplaceCommerceService(session).subscription_invoices(user.id, subscription_id)


async def _mp_sub_response(session: AsyncSession, user: User, subscription_id: int) -> dict:
    for item in await MarketplaceCommerceService(session).buyer_subscriptions(user.id):
        if item["id"] == subscription_id:
            return item
    raise NotFoundError("Subscription not found")


@router.post("/marketplace/subscriptions/{subscription_id}/cancel", response_model=MarketplaceSubscriptionResponse)
async def marketplace_subscription_cancel(subscription_id: int, body: CancelRequest, request: Request,
                                          user: User = Depends(get_current_user),
                                          session: AsyncSession = Depends(get_db_session),
                                          _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    await BillingService(session).cancel_listing_subscription(user, subscription_id, immediately=body.immediately,
                                                              request=request)
    await session.commit()
    return await _mp_sub_response(session, user, subscription_id)


@router.post("/marketplace/subscriptions/{subscription_id}/resume", response_model=MarketplaceSubscriptionResponse)
async def marketplace_subscription_resume(subscription_id: int, request: Request,
                                          user: User = Depends(get_current_user),
                                          session: AsyncSession = Depends(get_db_session),
                                          _rl: None = Depends(_write_limit)):
    await _guard_owner(session, BillingOwner(user_id=user.id), user, request, manage=True)
    await BillingService(session).resume_listing_subscription(user, subscription_id, request=request)
    await session.commit()
    return await _mp_sub_response(session, user, subscription_id)


@router.get("/publisher/sales", response_model=list[PublisherSaleResponse])
async def publisher_sales(before_id: int | None = Query(default=None, ge=1),
                          limit: int = Query(default=50, ge=1, le=100), user: User = Depends(get_current_user),
                          session: AsyncSession = Depends(get_db_session)):
    return await MarketplaceCommerceService(session).publisher_sales(user.id, before_id, limit)


@router.get("/publisher/subscriptions", response_model=PublisherSubscriptionsResponse)
async def publisher_subscriptions(user: User = Depends(get_current_user),
                                  session: AsyncSession = Depends(get_db_session)):
    return await MarketplaceCommerceService(session).publisher_subscriptions(user.id)


@router.get("/publisher/revenue", response_model=list[RevenueSummaryResponse])
async def publisher_revenue(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    """Revenue ATTRIBUTION for the caller's publisher profile. Payouts are not enabled."""
    from sqlalchemy import select
    from app.domain.marketplace.models import Publisher

    publisher = (await session.execute(select(Publisher).where(Publisher.user_id == user.id))).scalar_one_or_none()
    if publisher is None:
        return []
    return [RevenueSummaryResponse(**v) for v in (await BillingAdminService(session).revenue_summary(publisher.id)).values()]


@router.post("/test/complete")
async def test_complete(body: TestCompleteRequest, user: User = Depends(get_current_user),
                        session: AsyncSession = Depends(get_db_session)):
    """BILLING_PROVIDER=test only: delivers the signed events a real provider
    would send for a checkout the caller owns. Not available in production."""
    return {"events": await complete_test_checkout(session, user, body.session_id)}


# ----- organization ---------------------------------------------------------------

def _org(org_id: int) -> BillingOwner:
    return BillingOwner(org_id=org_id)


@org_router.get("", response_model=BillingOverviewResponse)
async def org_overview(org_id: int, request: Request, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_db_session)):
    await _guard_owner(session, _org(org_id), user, request, manage=False)
    return await _overview(session, _org(org_id))


@org_router.get("/usage", response_model=list[MeterLineResponse])
async def org_usage(org_id: int, request: Request, user: User = Depends(get_current_user),
                    session: AsyncSession = Depends(get_db_session)):
    await _guard_owner(session, _org(org_id), user, request, manage=False)
    return await _h_usage(session, _org(org_id))


@org_router.post("/checkout", response_model=CheckoutResponse, status_code=status.HTTP_201_CREATED)
async def org_checkout(org_id: int, body: CheckoutRequest, request: Request, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, _org(org_id), user, request, manage=True)
    return await _h_checkout(session, _org(org_id), user, body, request)


@org_router.post("/subscription/change", response_model=BillingOverviewResponse)
async def org_change(org_id: int, body: ChangePlanRequest, request: Request, user: User = Depends(get_current_user),
                     session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, _org(org_id), user, request, manage=True)
    return await _h_change(session, _org(org_id), user, body, request)


@org_router.post("/subscription/cancel", response_model=BillingOverviewResponse)
async def org_cancel(org_id: int, body: CancelRequest, request: Request, user: User = Depends(get_current_user),
                     session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, _org(org_id), user, request, manage=True)
    return await _h_cancel(session, _org(org_id), user, body, request)


@org_router.post("/subscription/resume", response_model=BillingOverviewResponse)
async def org_resume(org_id: int, request: Request, user: User = Depends(get_current_user),
                     session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, _org(org_id), user, request, manage=True)
    return await _h_resume(session, _org(org_id), user, request)


@org_router.post("/portal", response_model=UrlResponse)
async def org_portal(org_id: int, request: Request, user: User = Depends(get_current_user),
                     session: AsyncSession = Depends(get_db_session), _rl: None = Depends(_write_limit)):
    await _guard_owner(session, _org(org_id), user, request, manage=True)
    return UrlResponse(url=await BillingService(session).portal_url(_org(org_id), user))


@org_router.get("/invoices", response_model=list[InvoiceResponse])
async def org_invoices(org_id: int, request: Request, before_id: int | None = Query(default=None, ge=1),
                       limit: int = Query(default=25, ge=1, le=100), user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_db_session)):
    await _guard_owner(session, _org(org_id), user, request, manage=False)
    return await _h_invoices(session, _org(org_id), before_id, limit)


@org_router.get("/invoices/{invoice_id}/download")
async def org_invoice_download(org_id: int, invoice_id: int, request: Request,
                               format: str = Query(default="html", pattern="^(html|json)$"),
                               user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    await _guard_owner(session, _org(org_id), user, request, manage=False)
    return await _h_invoice_download(session, _org(org_id), invoice_id, format)


@org_router.get("/payments", response_model=list[PaymentResponse])
async def org_payments(org_id: int, request: Request, before_id: int | None = Query(default=None, ge=1),
                       limit: int = Query(default=25, ge=1, le=100), user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_db_session)):
    await _guard_owner(session, _org(org_id), user, request, manage=False)
    return await _h_payments(session, _org(org_id), before_id, limit)


@org_router.put("/owner", response_model=BillingOverviewResponse)
async def org_set_billing_owner(org_id: int, body: BillingOwnerRequest, request: Request,
                                user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    """Designate who manages payment. Only an organization owner may delegate it."""
    ctx = await OrganizationService(session).authorize(org_id, user, OrgPermission.ownership_transfer, request)
    await BillingService(session).set_billing_owner(ctx.org.id, user, body.user_id, request)
    await session.commit()
    return await _overview(session, _org(org_id))


# ----- webhook --------------------------------------------------------------------

@webhook_router.post("/{provider}", status_code=status.HTTP_200_OK)
async def receive_webhook(provider: str, request: Request, session: AsyncSession = Depends(get_db_session),
                          _rl: None = Depends(rate_limiter("billing_webhook", 600))):
    """Raw-body, signature-verified, idempotent. Always 200 once the event is
    durably stored (retries are driven from the stored row, not the sender)."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > _settings.billing_webhook_max_body_bytes:
        raise PayloadTooLargeError("Webhook body too large")
    body = await request.body()
    if len(body) > _settings.billing_webhook_max_body_bytes:
        raise PayloadTooLargeError("Webhook body too large")
    outcome = await BillingWebhookService(session).receive(
        provider, body, request.headers.get("stripe-signature") or request.headers.get("x-billing-signature"))
    return {"status": outcome}
