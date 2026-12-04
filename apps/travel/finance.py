from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.permissions import is_owner
from apps.audit.services import record_event
from apps.leads.models import Lead
from apps.leads.services import LeadActionError

from .billing import ZERO, _next_number, exact_money
from .booking_services import _lock_trip
from .models import (
    CreditNote,
    CreditNoteSeries,
    FinanceEntry,
    TravelCancellation,
    TravelInvoice,
    TravelRefund,
    TravelSupplier,
)

Kind = FinanceEntry.Kind
COST_KINDS = (Kind.BILL, Kind.ADVANCE, Kind.SETTLEMENT, Kind.APPLICATION, Kind.EXPENSE)
GST_COMPONENTS = ("cgst", "sgst", "igst")
DUPLICATE_MESSAGES = {
    "travel_finance_vendor_bill_once": "This bill number was already recorded for the vendor.",
    "travel_finance_cash_reference_once": "This payout reference is already in the trip journal.",
    "travel_finance_statement_reference_once": "This statement reference is already reconciled.",
    "travel_financeentry_token_key": "This journal submission was already used.",
}


def _lock_owner(request, lead_id):
    if not is_owner(request.user):
        raise LeadActionError("Posting trip finance requires an owner.")
    lead, _, deal = _lock_trip(Lead.objects.all(), lead_id)
    if deal and deal.currency != "INR":
        raise LeadActionError("The trip journal supports INR only.")
    return lead


def _active(lead):
    return FinanceEntry.objects.filter(lead=lead, void_entry__isnull=True).exclude(kind=Kind.VOID)


def _sum(rows, field="amount"):
    return rows.aggregate(total=Sum(field, default=ZERO))["total"]


def _positive(amount):
    value = exact_money(amount)
    if not value:
        raise LeadActionError("Enter a positive amount.")
    return value


def _date(posted_on, *, earliest=None):
    if posted_on is None or posted_on > timezone.localdate() or (earliest and posted_on < earliest):
        raise LeadActionError("Enter a date on or after the related entry and no later than today.")


def _append(request, lead, kind, **fields):
    try:
        with transaction.atomic():
            entry = FinanceEntry.objects.create(lead=lead, kind=kind, posted_by=request.user, **fields)
    except IntegrityError as exc:
        conflict = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if conflict in DUPLICATE_MESSAGES:
            raise LeadActionError(DUPLICATE_MESSAGES[conflict]) from exc
        raise
    if kind != Kind.REFUND_PAID:  # The payout service already records its domain audit event.
        record_event(
            request,
            f"travel.finance_{kind}",
            target=entry,
            branch=lead.branch,
            changes={"amount": str(entry.amount), "original": entry.original_id},
        )
    return entry


def _replay(request, lead, kind, token, fields):
    if token is None:
        raise LeadActionError("Reload the form to obtain a new posting token.")
    existing = FinanceEntry.objects.filter(token=token).first()
    if existing and (
        existing.kind != kind
        or existing.lead_id != lead.pk
        or existing.posted_by_id != request.user.pk
        or any(getattr(existing, field) != value for field, value in fields.items())
    ):
        raise LeadActionError("This submission token was already used for a different posting.")
    return existing


def require_credit_for_refund(case, amount):
    invoice = TravelInvoice.objects.filter(lead_id=case.lead_id).first()
    if invoice and _sum(_active(case.lead).filter(kind=Kind.CREDIT, note__invoice=invoice)) < amount:
        raise LeadActionError(
            "Issue enough effective credit against the cancelled invoice before processing the refund."
        )


@transaction.atomic
def post_credit_note(request, lead_id, *, taxable_amount, reason, token):
    lead = _lock_owner(request, lead_id)
    reason = reason.strip()
    if not reason or len(reason) > 200:
        raise LeadActionError("Enter the reason for the credit note.")
    taxable_amount = _positive(taxable_amount)
    existing = _replay(request, lead, Kind.CREDIT, token, {"description": reason})
    if existing:
        if existing.note.taxable_amount != taxable_amount:
            raise LeadActionError("This submission token was already used for a different credit amount.")
        return existing
    invoice = TravelInvoice.objects.filter(lead=lead).first()
    cancellation = TravelCancellation.objects.filter(lead=lead).first()
    if not invoice or not cancellation:
        raise LeadActionError("Credit notes require an issued invoice and its recorded travel cancellation.")
    effective = _active(lead).filter(kind=Kind.CREDIT, note__invoice=invoice)
    if taxable_amount > invoice.taxable_amount - _sum(effective, "note__taxable_amount"):
        raise LeadActionError("The credit exceeds the remaining taxable amount on the invoice.")
    tax = {
        component: exact_money(taxable_amount * getattr(invoice, component) / invoice.taxable_amount)
        for component in GST_COMPONENTS
    }
    total = taxable_amount + sum(tax.values())
    today = timezone.localdate()
    note = CreditNote.objects.create(
        invoice=invoice,
        cancellation=cancellation,
        reason=reason,
        taxable_amount=taxable_amount,
        total=total,
        issued_on=today,
        number=_next_number(today, series_model=CreditNoteSeries, prefix="CN"),
        **tax,
    )
    return _append(
        request, lead, Kind.CREDIT, note=note, token=token, description=reason, posted_on=today, amount=total
    )


def record_refund_payout(request, refund):
    """Called in the existing payout transaction, with the same enquiry lock held."""
    return _append(
        request,
        refund.cancellation.lead,
        Kind.REFUND_PAID,
        refund=refund,
        posted_on=refund.paid_on,
        reference=refund.reference,
        amount=refund.amount,
    )


@transaction.atomic
def reconcile_refund(request, lead_id, *, amount, payout_reference, reference, posted_on):
    lead = _lock_owner(request, lead_id)
    refund = TravelRefund.objects.filter(cancellation__lead=lead, status=TravelRefund.Status.PAID).first()
    if refund is None or not refund.journal.filter(kind=Kind.REFUND_PAID).exists():
        raise LeadActionError("Record an approved payout before reconciling it.")
    _date(posted_on, earliest=refund.paid_on)
    if _positive(amount) != refund.amount or payout_reference.strip().casefold() != refund.reference.casefold():
        raise LeadActionError("The statement amount and payout reference must match the recorded refund exactly.")
    reference = _reference(reference)
    prior = refund.journal.filter(kind=Kind.REFUND_RECONCILED).first()
    if prior:
        if prior.reference.casefold() != reference.casefold() or prior.posted_on != posted_on:
            raise LeadActionError("The refund is already reconciled against different statement evidence.")
        return prior
    return _append(
        request, lead, Kind.REFUND_RECONCILED, refund=refund, amount=amount, reference=reference, posted_on=posted_on
    )


def _reference(value, *, required=True):
    clean = value.strip()
    if (required and not clean) or len(clean) > 80:
        raise LeadActionError("Enter a reference of up to 80 characters.")
    return clean


def _source(lead, pk, kind):
    entry = FinanceEntry.objects.filter(lead=lead, pk=pk, kind=kind).first()
    if entry is None:
        raise LeadActionError("Select the related bill or advance from this trip.")
    return entry


@transaction.atomic
def post_cost(
    request,
    lead_id,
    *,
    kind,
    amount,
    posted_on,
    token,
    vendor_id=None,
    bill_id=None,
    advance_id=None,
    reference="",
    description="",
    due_on=None,
):
    lead = _lock_owner(request, lead_id)
    if kind not in COST_KINDS:
        raise LeadActionError("Select a supported cost or settlement action.")
    amount = _positive(amount)
    description = description.strip()
    if len(description) > 200 or (kind == Kind.EXPENSE and not description):
        raise LeadActionError("Enter an expense description of up to 200 characters.")
    bill = _source(lead, bill_id, Kind.BILL) if kind in (Kind.SETTLEMENT, Kind.APPLICATION) else None
    advance = _source(lead, advance_id, Kind.ADVANCE) if kind == Kind.APPLICATION else None
    if bill:
        vendor_id = bill.vendor_id
    elif kind in (Kind.BILL, Kind.ADVANCE):
        if not TravelSupplier.objects.filter(pk=vendor_id).exists():
            raise LeadActionError("Select an existing vendor.")
    else:
        vendor_id = None
    reference = _reference(reference, required=kind in (Kind.BILL, Kind.ADVANCE, Kind.SETTLEMENT))
    if kind == Kind.BILL:
        if due_on is None or posted_on is None or due_on < posted_on:
            raise LeadActionError("Set the bill due date on or after its bill date.")
    elif due_on is not None:
        raise LeadActionError("Due dates apply to vendor bills.")
    related_dates = [item.posted_on for item in (bill, advance) if item]
    _date(posted_on, earliest=max(related_dates, default=None))
    fields = {
        "posted_on": posted_on,
        "due_on": due_on,
        "amount": amount,
        "description": description,
        "reference": reference,
        "vendor_id": vendor_id,
        "bill_id": bill.pk if bill else None,
        "advance_id": advance.pk if advance else None,
    }
    existing = _replay(request, lead, kind, token, fields)
    if existing:
        return existing
    effective = _active(lead)
    if bill:
        if hasattr(bill, "void_entry") or amount > bill.amount - _sum(effective.filter(bill=bill)):
            raise LeadActionError("The posting exceeds the outstanding balance on the active bill.")
    if advance:
        if advance.vendor_id != bill.vendor_id or hasattr(advance, "void_entry"):
            raise LeadActionError("Select an active advance for the bill's vendor.")
        if amount > advance.amount - _sum(effective.filter(advance=advance)):
            raise LeadActionError("The posting exceeds the unapplied advance.")
    return _append(request, lead, kind, token=token, **fields)


@transaction.atomic
def void_entry(request, lead_id, entry_id, *, reason):
    lead = _lock_owner(request, lead_id)
    entry = FinanceEntry.objects.filter(lead=lead, pk=entry_id).first()
    if not entry or entry.kind not in (*COST_KINDS, Kind.CREDIT):
        raise LeadActionError("This journal entry cannot be voided.")
    reason = reason.strip()
    if not reason or len(reason) > 200:
        raise LeadActionError("Enter a void reason of up to 200 characters.")
    prior = getattr(entry, "void_entry", None)
    if prior:
        if prior.description != reason:
            raise LeadActionError("This entry already has a recorded void reason.")
        return prior
    effective = _active(lead)
    if effective.filter(bill=entry).exists() or effective.filter(advance=entry).exists():
        raise LeadActionError("Void the active applications or settlements before voiding their source.")
    if entry.kind == Kind.CREDIT:
        refund = TravelRefund.objects.filter(
            cancellation=entry.note.cancellation, status__in=[TravelRefund.Status.APPROVED, TravelRefund.Status.PAID]
        ).first()
        if refund and _sum(effective.filter(kind=Kind.CREDIT).exclude(pk=entry.pk)) < refund.amount:
            raise LeadActionError("This credit supports an approved or paid refund and cannot be voided.")
    return _append(
        request,
        lead,
        Kind.VOID,
        original=entry,
        description=reason,
        amount=entry.amount,
        posted_on=timezone.localdate(),
    )


def position(lead):
    """Accrued per-trip INR position. Cash movements never become a second expense."""
    rows = list(_active(lead).select_related("vendor", "note").order_by("posted_on", "pk"))
    bills = [row for row in rows if row.kind == Kind.BILL]
    advances = [row for row in rows if row.kind == Kind.ADVANCE]
    expense_total = sum((row.amount for row in rows if row.kind == Kind.EXPENSE), ZERO)
    credit_total = sum((row.note.taxable_amount for row in rows if row.kind == Kind.CREDIT), ZERO)
    applied_bills, applied_advances = {}, {}
    for row in rows:
        if row.bill_id:
            applied_bills[row.bill_id] = applied_bills.get(row.bill_id, ZERO) + row.amount
        if row.advance_id:
            applied_advances[row.advance_id] = applied_advances.get(row.advance_id, ZERO) + row.amount
    for bill in bills:
        bill.outstanding = bill.amount - applied_bills.get(bill.pk, ZERO)
    for advance in advances:
        advance.available = advance.amount - applied_advances.get(advance.pk, ZERO)
    billed_cost = sum((row.amount for row in bills), ZERO)
    invoice = getattr(lead, "travel_invoice", None)
    revenue = (invoice.taxable_amount if invoice else ZERO) - credit_total
    return {
        "invoice": invoice,
        "bills": bills,
        "advances": advances,
        "vendor_cost": billed_cost,
        "expenses": expense_total,
        "revenue": revenue,
        "credited_taxable": credit_total,
        "vendor_outstanding": sum((row.outstanding for row in bills), ZERO),
        "advance_available": sum((row.available for row in advances), ZERO),
        "profit": revenue - billed_cost - expense_total,
    }
