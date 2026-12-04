from decimal import Decimal, InvalidOperation

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.accounts.assignment import can_reassign
from apps.audit.services import record_event
from apps.integrations.models import InboundEvent, OutboundTask
from apps.leads.services import LeadActionError
from apps.organizations.gst import GSTIN_FORMAT, SAC_FORMAT, STATE_NAMES
from apps.organizations.models import Business
from apps.sales.models import Payment

from .booking_services import _lock_trip
from .models import BookingInstallment, InstallmentApplication, InvoicePayment, InvoiceSeries, Quotation, TravelInvoice

ZERO = Decimal("0.00")
PAISE = Decimal("0.01")
MAX_MONEY = Decimal("9999999999.99")


def exact_money(amount):
    if not amount.is_finite() or not ZERO <= amount <= MAX_MONEY or amount != amount.quantize(PAISE):
        raise LeadActionError("The amount must match exactly to the paise. Review the agreed price and GST.")
    return amount.quantize(PAISE)


def price_invoice(business, total, quotation, place):
    total = exact_money(total)
    if not total:
        raise LeadActionError("An invoice must have a positive total.")
    if business.gst_mode == Business.GSTMode.GST:
        try:
            GSTIN_FORMAT(business.gstin)
            SAC_FORMAT(business.gst_sac)
        except ValidationError as exc:
            raise LeadActionError("Set the seller GSTIN and service accounting code in Business settings.") from exc
        if (
            business.gstin[:2] not in STATE_NAMES
            or not business.address.strip()
            or business.gst_rate is None
            or not ZERO < business.gst_rate <= Decimal("100")
        ):
            raise LeadActionError("Complete the domestic GST profile in Business settings.")
        if place not in STATE_NAMES:
            raise LeadActionError("Select the legally applicable place of supply.")
        rate = business.gst_rate
    elif business.gst_mode == Business.GSTMode.NONE:
        if business.gstin or business.gst_sac or business.gst_rate is not None:
            raise LeadActionError("Review the unregistered billing profile in Business settings.")
        rate = ZERO
    else:
        raise LeadActionError("Configure the billing GST profile in Business settings before issuing invoices.")

    if quotation:
        subtotal, discount = quotation.subtotal, quotation.discount
        taxable = exact_money(subtotal - discount)
    else:
        taxable = exact_money(total * 100 / (100 + rate))
        subtotal, discount = taxable, ZERO
    tax = exact_money(taxable * rate / 100)
    if taxable + tax != total or (quotation and quotation.tax != tax):
        raise LeadActionError("The calculated GST and total do not match the agreed quotation or booking.")
    if rate and place == business.gstin[:2]:
        cgst = sgst = exact_money(tax / 2)
        igst = ZERO
    else:
        cgst = sgst = ZERO
        igst = tax
    return {
        "subtotal": subtotal,
        "discount": discount,
        "taxable_amount": taxable,
        "gst_rate": rate,
        "cgst": cgst,
        "sgst": sgst,
        "igst": igst,
        "total": total,
    }


def _schedule(rows, issued_on, due_on, total):
    if due_on < issued_on:
        raise LeadActionError("Invoice due date cannot precede the issue date.")
    if not rows:
        return [(due_on, total)]
    if len(rows) > 24:
        raise LeadActionError("Use up to 24 installments.")
    dates = [date for date, _ in rows]
    if dates != sorted(set(dates)) or dates[0] < issued_on or dates[-1] != due_on:
        raise LeadActionError("Installment dates must increase from issue date through the invoice due date.")
    amounts = [exact_money(amount) for _, amount in rows]
    if not all(amounts) or sum(amounts) != total:
        raise LeadActionError("Positive installments must add up to the invoice total exactly.")
    return rows


def _next_number(today, *, series_model=InvoiceSeries, prefix="INV"):
    fiscal_year = today.year if today.month >= 4 else today.year - 1
    series_model.objects.get_or_create(fiscal_year=fiscal_year)
    series = series_model.objects.select_for_update().get(pk=fiscal_year)
    if series.last_number >= 999999:
        raise LeadActionError("The document number series for this financial year is full.")
    series.last_number += 1
    series.save(update_fields=["last_number"])
    return f"{prefix}{fiscal_year % 100:02d}{(fiscal_year + 1) % 100:02d}-{series.last_number:06d}"


@transaction.atomic
def issue_invoice(
    request,
    scoped_leads,
    lead_id,
    *,
    due_on,
    place_of_supply,
    billing_address,
    customer_gstin="",
    quotation=None,
    installments=(),
):
    if not can_reassign(request.user):
        raise LeadActionError("Issuing an invoice requires an owner or manager.")
    lead, booking, deal = _lock_trip(scoped_leads, lead_id)
    previous = TravelInvoice.objects.filter(lead=lead).first()
    if previous:
        return previous
    if lead.status == lead.Status.LOST or (deal and not deal.is_active) or (booking and booking.status == "cancelled"):
        raise LeadActionError("This enquiry or booking is closed for billing.")
    accepted = Quotation.objects.filter(lead=lead, status=Quotation.Status.ACCEPTED)
    if quotation:
        quotation = accepted.filter(pk=quotation.pk).first()
        if quotation is None:
            raise LeadActionError("Choose an accepted quotation from this enquiry.")
        if quotation.currency != "INR":
            raise LeadActionError("Phase 24 invoices support only INR.")
    elif accepted.exists():
        raise LeadActionError("Select the accepted quotation for this invoice.")
    if booking:
        if deal.currency != "INR" or (quotation and quotation.grand_total != deal.amount):
            raise LeadActionError("The quotation and booking currency and total must agree in INR.")
        total = deal.amount
    elif quotation and lead.is_open and deal is None:
        total = quotation.grand_total
    else:
        raise LeadActionError("Issue an invoice from an accepted quotation or a travel booking.")

    today = timezone.localdate()
    business = lead.branch.business
    price = price_invoice(business, total, quotation, place_of_supply)
    schedule = _schedule(installments, today, due_on, total)
    if business.gst_mode == Business.GSTMode.GST and not billing_address.strip():
        raise LeadActionError("Enter the recipient billing address for a GST invoice.")
    travel = getattr(lead, "travel", None)
    destination = booking.destination if booking else (travel.destination if travel else "")
    description = f"Travel services - {destination}" if destination else "Travel services"
    invoice = TravelInvoice.objects.create(
        lead=lead,
        quotation=quotation,
        number=_next_number(today),
        issued_on=today,
        due_on=due_on,
        issued_by=request.user,
        seller_name=business.name,
        seller_address=business.address,
        seller_gstin=business.gstin,
        sac=business.gst_sac,
        customer_name=lead.customer.name,
        billing_address=billing_address,
        customer_gstin=customer_gstin,
        place_of_supply=place_of_supply,
        supply_name=STATE_NAMES.get(place_of_supply, ""),
        description=description,
        booking_reference=booking.reference if booking else "",
        **price,
    )
    BookingInstallment.objects.bulk_create(
        [
            BookingInstallment(invoice=invoice, position=index, due_on=date, amount=amount)
            for index, (date, amount) in enumerate(schedule, 1)
        ]
    )
    record_event(
        request,
        "travel.invoice_issued",
        target=invoice,
        branch=lead.branch,
        changes={"total": [None, str(total)], "installments": len(schedule)},
    )
    return invoice


def installments_with_paid(invoice):
    return invoice.installments.annotate(
        applied=Sum(
            "applications__amount", filter=Q(applications__reconciliation__payment__is_void=False), default=ZERO
        )
    )


def _provider_amount(value):
    try:
        return exact_money(Decimal(str(value)))
    except (InvalidOperation, LeadActionError):
        return None


def _razorpay_evidence(deal, payment):
    payment_id = payment.reference.partition(":")[2]
    candidates = InboundEvent.objects.filter(
        provider="razorpay", status=InboundEvent.Status.PROCESSED, payment_reference=payment_id
    )
    # The inbox normalizes the provider event key by payment ID. Ambiguous older records need review.
    events = list(candidates.order_by("pk")[:2])
    if len(events) != 1:
        raise LeadActionError("Reconciliation requires one matching processed Razorpay capture.")
    event = events[0]
    payload = event.payload
    link = payload.get("payment_link_id")
    content_type = ContentType.objects.get_for_model(deal)
    task = (
        OutboundTask.objects.filter(
            provider="razorpay",
            kind="create_payment_link",
            status=OutboundTask.Status.SENT,
            provider_reference=link,
            content_type=content_type,
            object_id=deal.pk,
        ).first()
        if link
        else None
    )
    if (
        not task
        or payload.get("payment_id") != payment_id
        or task.result.get("paid") is not True
        or payload.get("currency") != deal.currency
        or payload.get("link_currency") != deal.currency
        or task.payload.get("currency", "INR") != deal.currency
        or payload.get("payment_status") != "captured"
        or payload.get("link_status") != "paid"
        or payload.get("method") != payment.method
        or _provider_amount(payload.get("amount")) != payment.amount
        or _provider_amount(task.payload.get("amount")) != payment.amount
    ):
        raise LeadActionError("The recorded payment, captured event and paid Razorpay link do not match exactly.")
    return event


@transaction.atomic
def apply_payment(request, scoped_leads, lead_id, payment_id):
    if not can_reassign(request.user):
        raise LeadActionError("Payment reconciliation requires an owner or manager.")
    lead, booking, deal = _lock_trip(scoped_leads, lead_id)
    invoice = TravelInvoice.objects.filter(lead=lead).first()
    if invoice is None or booking is None or not deal.is_active or booking.status == "cancelled":
        raise LeadActionError("Payment application requires an invoice and an active booking.")
    payment = Payment.objects.select_for_update().filter(deal=deal, pk=payment_id, is_void=False).first()
    if payment is None:
        raise LeadActionError("Select a non-void payment from this booking.")
    if deal.amount != invoice.total or invoice.currency != deal.currency:
        raise LeadActionError("The invoice and booking disagree in amount or currency.")
    existing = InvoicePayment.objects.filter(payment=payment).first()
    if existing:
        if existing.invoice_id != invoice.pk:
            raise LeadActionError("This payment is already reconciled to another invoice.")
        return existing
    evidence = None
    if payment.reference.lower().startswith("razorpay:"):
        if Payment.objects.filter(reference__iexact=payment.reference).exclude(pk=payment.pk).exists():
            raise LeadActionError("The Razorpay payment reference appears more than once in the ledger.")
        evidence = _razorpay_evidence(deal, payment)
        if InvoicePayment.objects.filter(razorpay_event=evidence).exists():
            raise LeadActionError("The Razorpay capture is already reconciled.")
    elif (
        payment.reference
        and Payment.objects.filter(deal=deal, is_void=False, reference__iexact=payment.reference)
        .exclude(pk=payment.pk)
        .exists()
    ):
        raise LeadActionError("The receipt reference appears more than once on this booking. Review the ledger.")

    installments = list(installments_with_paid(invoice))
    if sum(item.amount for item in installments) != invoice.total or any(
        item.applied > item.amount for item in installments
    ):
        raise LeadActionError("Installments and their applications do not match the invoice ledger.")
    remaining = payment.amount
    if remaining <= ZERO or remaining > sum(item.amount - item.applied for item in installments):
        raise LeadActionError("The full payment does not fit the remaining invoice installments.")
    record = InvoicePayment.objects.create(
        invoice=invoice, payment=payment, razorpay_event=evidence, applied_by=request.user
    )
    allocations = []
    for item in installments:
        allocation = min(remaining, item.amount - item.applied)
        if allocation > ZERO:
            allocations.append(InstallmentApplication(reconciliation=record, installment=item, amount=allocation))
        remaining -= allocation
        if not remaining:
            break
    InstallmentApplication.objects.bulk_create(allocations)
    record_event(
        request,
        "travel.invoice_payment_applied",
        target=invoice,
        branch=lead.branch,
        changes={"payment": payment.pk, "amount": str(payment.amount), "allocations": len(allocations)},
    )
    return record
