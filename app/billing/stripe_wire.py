"""Stripe event wire format -> normalized events. Shared by the Stripe
provider and the test provider (which emits the same shapes), so the
webhook pipeline is exercised identically in both."""
import json
from datetime import datetime, timezone

from app.billing.base import (
    NormalizedEvent, RawEvent, SubscriptionSnapshot, WebhookPayloadError,
)


def _dt(value) -> datetime | None:
    if value in (None, 0):
        return None
    return datetime.fromtimestamp(int(value), tz=timezone.utc)


def parse_raw_event(body: bytes) -> RawEvent:
    try:
        event = json.loads(body)
        return RawEvent(
            id=str(event["id"])[:120], type=str(event["type"])[:80],
            created=_dt(event["created"]) or datetime.now(timezone.utc),
            object=dict(event["data"]["object"]), payload=event,
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise WebhookPayloadError("unparsable event") from exc


def subscription_snapshot(obj: dict) -> SubscriptionSnapshot:
    items = ((obj.get("items") or {}).get("data")) or []
    item = items[0] if items else {}
    price = item.get("price") or {}
    # Newer API versions carry the period on the item, older on the subscription.
    start = obj.get("current_period_start") or item.get("current_period_start")
    end = obj.get("current_period_end") or item.get("current_period_end")
    return SubscriptionSnapshot(
        subscription_id=str(obj["id"]), customer_id=str(obj.get("customer") or ""),
        status=str(obj.get("status") or "incomplete"),
        price_id=price.get("id"), quantity=int(item.get("quantity") or obj.get("quantity") or 1),
        interval=((price.get("recurring") or {}).get("interval")),
        period_start=_dt(start), period_end=_dt(end),
        cancel_at_period_end=bool(obj.get("cancel_at_period_end")),
        canceled_at=_dt(obj.get("canceled_at")), trial_end=_dt(obj.get("trial_end")),
        metadata=dict(obj.get("metadata") or {}),
    )


def _invoice(obj: dict) -> dict:
    lines = []
    for line in ((obj.get("lines") or {}).get("data")) or []:
        lines.append({
            "description": str(line.get("description") or "")[:200],
            "amount_cents": int(line.get("amount") or 0),
            "quantity": int(line.get("quantity") or 1),
        })
    transitions = obj.get("status_transitions") or {}
    details = ((obj.get("parent") or {}).get("subscription_details")) or obj.get("subscription_details") or {}
    return {
        "subscription_metadata": dict(details.get("metadata") or {}),
        "invoice_id": str(obj["id"]), "customer_id": str(obj.get("customer") or ""),
        "subscription_id": obj.get("subscription") or ((obj.get("parent") or {}).get("subscription_details") or {}).get("subscription"),
        "number": obj.get("number"), "status": obj.get("status") or "draft",
        "currency": str(obj.get("currency") or "usd").upper(),
        "subtotal_cents": int(obj.get("subtotal") or 0), "tax_cents": int(obj.get("tax") or 0),
        "total_cents": int(obj.get("total") or 0), "amount_paid_cents": int(obj.get("amount_paid") or 0),
        "period_start": _dt(obj.get("period_start")), "period_end": _dt(obj.get("period_end")),
        "lines": lines, "hosted_invoice_url": obj.get("hosted_invoice_url"), "pdf_url": obj.get("invoice_pdf"),
        "issued_at": _dt(obj.get("created")), "paid_at": _dt(transitions.get("paid_at")),
        "payment_id": obj.get("payment_intent"),
    }


def normalize_stripe_event(event: RawEvent) -> list[NormalizedEvent]:
    obj, kind = event.object, event.type
    if kind == "checkout.session.completed":
        return [NormalizedEvent("checkout.completed", {
            "session_id": obj.get("id"), "customer_id": obj.get("customer"),
            "subscription_id": obj.get("subscription"), "payment_id": obj.get("payment_intent"),
            "mode": obj.get("mode"), "amount_total": obj.get("amount_total"),
            "currency": str(obj.get("currency") or "usd").upper(),
            "payment_status": obj.get("payment_status"),
        })]
    if kind in ("customer.subscription.created", "customer.subscription.updated"):
        snap = subscription_snapshot(obj)
        return [NormalizedEvent("subscription.updated", {}, snap)]
    if kind == "customer.subscription.deleted":
        snap = subscription_snapshot(obj)
        return [NormalizedEvent("subscription.deleted", {}, snap)]
    if kind in ("invoice.created", "invoice.finalized", "invoice.updated", "invoice.voided",
                "invoice.marked_uncollectible", "invoice.paid", "invoice.payment_succeeded"):
        return [NormalizedEvent("invoice.upsert", _invoice(obj))]
    if kind == "invoice.payment_failed":
        data = _invoice(obj)
        out = [NormalizedEvent("invoice.upsert", data)]
        if data.get("payment_id"):
            out.append(NormalizedEvent("payment.failed", {
                "payment_id": data["payment_id"], "customer_id": data["customer_id"],
                "invoice_id": data["invoice_id"], "amount_cents": int(obj.get("amount_due") or 0),
                "currency": data["currency"],
                "failure_code": str(obj.get("last_finalization_error", {}).get("code") or "payment_failed")[:64],
            }))
        return out
    if kind == "payment_intent.succeeded":
        return [NormalizedEvent("payment.succeeded", {
            "payment_id": obj.get("id"), "customer_id": obj.get("customer"),
            "invoice_id": obj.get("invoice"), "amount_cents": int(obj.get("amount_received") or obj.get("amount") or 0),
            "currency": str(obj.get("currency") or "usd").upper(),
        })]
    if kind == "payment_intent.payment_failed":
        err = obj.get("last_payment_error") or {}
        return [NormalizedEvent("payment.failed", {
            "payment_id": obj.get("id"), "customer_id": obj.get("customer"),
            "invoice_id": obj.get("invoice"), "amount_cents": int(obj.get("amount") or 0),
            "currency": str(obj.get("currency") or "usd").upper(),
            "failure_code": str(err.get("code") or "payment_failed")[:64],
        })]
    if kind == "charge.refunded":
        return [NormalizedEvent("refund.updated", {
            "payment_id": obj.get("payment_intent"), "amount_refunded_cents": int(obj.get("amount_refunded") or 0),
            "amount_cents": int(obj.get("amount") or 0), "currency": str(obj.get("currency") or "usd").upper(),
        })]
    return []  # unhandled types are acknowledged and ignored
