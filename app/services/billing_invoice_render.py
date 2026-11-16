"""Downloadable invoice record: a self-contained HTML document rendered
from OUR stored invoice (not fetched from a third party). All dynamic
values are HTML-escaped; the response is served with a locked-down CSP."""
from html import escape

from app.domain.billing.models import Invoice


def money(cents: int, currency: str) -> str:
    return f"{currency.upper()} {cents / 100:,.2f}"


def render_invoice_html(invoice: Invoice, customer_label: str) -> str:
    rows = "".join(
        f"<tr><td>{escape(str(line.get('description', '')))}</td><td class='n'>{int(line.get('quantity', 1))}</td>"
        f"<td class='n'>{escape(money(int(line.get('amount_cents', 0)), invoice.currency))}</td></tr>"
        for line in invoice.lines or []
    ) or "<tr><td colspan='3'>No line items recorded</td></tr>"

    def day(value):
        return escape(value.strftime("%Y-%m-%d")) if value else "-"

    number = escape(invoice.number or f"INV-{invoice.id}")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Invoice {number}</title>
<style>body{{font:14px system-ui,sans-serif;max-width:720px;margin:2rem auto;color:#111}}
table{{width:100%;border-collapse:collapse;margin:1rem 0}}td,th{{padding:.4rem;border-bottom:1px solid #ddd;text-align:left}}
.n{{text-align:right}}h1{{margin:0}}.muted{{color:#555}}</style></head><body>
<h1>Invoice {number}</h1><p class="muted">Status: {escape(invoice.status)} &middot; Issued {day(invoice.issued_at)} &middot; Paid {day(invoice.paid_at)}</p>
<p>Billed to: {escape(customer_label)}<br>Period: {day(invoice.period_start)} &ndash; {day(invoice.period_end)}</p>
<table><thead><tr><th>Description</th><th class="n">Qty</th><th class="n">Amount</th></tr></thead><tbody>{rows}</tbody></table>
<table><tr><td>Subtotal</td><td class="n">{escape(money(invoice.subtotal_cents, invoice.currency))}</td></tr>
<tr><td>Tax</td><td class="n">{escape(money(invoice.tax_cents, invoice.currency))}</td></tr>
<tr><td><b>Total</b></td><td class="n"><b>{escape(money(invoice.total_cents, invoice.currency))}</b></td></tr>
<tr><td>Paid</td><td class="n">{escape(money(invoice.amount_paid_cents, invoice.currency))}</td></tr>
<tr><td>Refunded</td><td class="n">{escape(money(invoice.amount_refunded_cents, invoice.currency))}</td></tr></table>
</body></html>"""
