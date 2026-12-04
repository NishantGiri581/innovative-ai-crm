from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.assignment import can_reassign
from apps.accounts.permissions import is_owner
from apps.audit.services import record_event
from apps.leads.services import LeadActionError
from apps.sales.models import Deal
from apps.sales.selectors import balance_of

from .models import TravelCancellation, TravelRefund

Status = TravelRefund.Status


def validate_amounts(deal, *, supplier_penalty, eligible_amount):
    for value in (supplier_penalty, eligible_amount):
        if value is not None and (
            not value.is_finite()
            or not 0 <= value <= Decimal("9999999999.99")
            or value != value.quantize(Decimal("0.01"))
        ):
            raise LeadActionError("Enter a non-negative amount with no more than two decimal places.")
    if eligible_amount:
        received = balance_of(deal)[0] if deal else 0
        if eligible_amount > received:
            raise LeadActionError("Refund eligibility cannot exceed non-void payments received.")


def create_refund(request, cancellation):
    if cancellation.eligible_amount:
        refund = TravelRefund.objects.create(
            cancellation=cancellation, amount=cancellation.eligible_amount, requested_by=request.user
        )
        record_event(
            request,
            "travel.refund_requested",
            target=refund,
            branch=cancellation.lead.branch,
            changes={"amount": [None, str(refund.amount)]},
        )


def _locked_case(request, scoped_leads, lead_id):
    if not can_reassign(request.user):
        raise LeadActionError("Finance actions require an owner or manager.")
    lead = scoped_leads.select_for_update(of=("self",)).filter(pk=lead_id, pipeline__preset="travel").first()
    if lead is None:
        raise LeadActionError("This enquiry is not available to you.")
    deal = Deal.objects.select_for_update().filter(lead=lead).first()
    cancellation = TravelCancellation.objects.select_for_update().filter(lead=lead).first()
    if cancellation is None:
        raise LeadActionError("This enquiry has no recorded cancellation.")
    return cancellation, deal


@transaction.atomic
def assess(request, scoped_leads, lead_id, *, supplier_penalty=None, eligible_amount=None):
    case, deal = _locked_case(request, scoped_leads, lead_id)
    if case.supplier_penalty is not None:
        supplier_penalty = None
    if case.eligible_amount is not None:
        eligible_amount = None
    validate_amounts(deal, supplier_penalty=supplier_penalty, eligible_amount=eligible_amount)
    changes = {}
    if supplier_penalty is not None:
        case.supplier_penalty = supplier_penalty
        changes["supplier_penalty"] = [None, str(supplier_penalty)]
    if eligible_amount is not None:
        case.eligible_amount = eligible_amount
        changes["eligible_amount"] = [None, str(eligible_amount)]
    if changes:
        case.save(update_fields=list(changes))
        if eligible_amount:
            create_refund(request, case)
        record_event(request, "travel.cancellation_assessed", target=case, branch=case.lead.branch, changes=changes)
    return case


def _locked_refund(case):
    refund = TravelRefund.objects.select_for_update().filter(cancellation=case).first()
    if refund is None:
        raise LeadActionError("There is no eligible refund to process.")
    return refund


@transaction.atomic
def review(request, scoped_leads, lead_id, *, approve, note=""):
    if not is_owner(request.user):
        raise LeadActionError("Refund decisions require an owner.")
    case, deal = _locked_case(request, scoped_leads, lead_id)
    refund = _locked_refund(case)
    status = Status.APPROVED if approve else Status.REJECTED
    if refund.status == status or (approve and refund.status == Status.PAID):
        return refund
    if refund.status != Status.PENDING and not (not approve and refund.status == Status.APPROVED):
        raise LeadActionError("This refund already has a decision.")
    if approve:
        from .finance import require_credit_for_refund

        validate_amounts(deal, supplier_penalty=None, eligible_amount=refund.amount)
        require_credit_for_refund(case, refund.amount)
    elif not note.strip():
        raise LeadActionError("Enter a reason for rejecting the refund.")
    prior = refund.status
    refund.status = status
    refund.reviewed_at = timezone.now()
    refund.reviewed_by = request.user
    refund.review_note = note
    refund.save(update_fields=["status", "reviewed_at", "reviewed_by", "review_note"])
    record_event(
        request,
        f"travel.refund_{status}",
        target=refund,
        branch=case.lead.branch,
        changes={"status": [prior, status], "review_note": [None, note]} if note else {"status": [prior, status]},
    )
    return refund


def record_paid(request, scoped_leads, lead_id, *, paid_on, reference):
    from .finance import record_refund_payout, require_credit_for_refund

    try:
        with transaction.atomic():
            case, deal = _locked_case(request, scoped_leads, lead_id)
            refund = _locked_refund(case)
            if refund.status == Status.PAID:
                if refund.paid_on != paid_on or refund.reference.casefold() != reference.strip().casefold():
                    raise LeadActionError("This refund already has different recorded payout evidence.")
                return refund
            if refund.status != Status.APPROVED:
                raise LeadActionError("An owner must approve the refund before a payout is recorded.")
            if not timezone.localdate(refund.reviewed_at) <= paid_on <= timezone.localdate():
                raise LeadActionError("The payout date must be on or after approval and cannot be in the future.")
            reference = reference.strip()
            if not reference:
                raise LeadActionError("Enter the reference from the completed external payout.")
            validate_amounts(deal, supplier_penalty=None, eligible_amount=refund.amount)
            require_credit_for_refund(case, refund.amount)
            refund.status = Status.PAID
            refund.paid_on = paid_on
            refund.reference = reference
            refund.recorded_at = timezone.now()
            refund.recorded_by = request.user
            refund.save(update_fields=["status", "paid_on", "reference", "recorded_at", "recorded_by"])
            record_refund_payout(request, refund)
            record_event(
                request,
                "travel.refund_paid",
                target=refund,
                branch=case.lead.branch,
                changes={"amount": [None, str(refund.amount)], "paid_on": [None, paid_on.isoformat()]},
            )
            return refund
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint == "travel_refund_unique_reference":
            raise LeadActionError("This payout reference was already recorded.") from exc
        raise
