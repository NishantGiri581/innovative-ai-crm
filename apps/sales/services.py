"""Closing enquiries and recording payments.

Each operation is one short transaction: lock the enquiry (or deal) row, re-check its state,
write all rows (deal / booking / payment, enquiry stage, timeline, audit) and commit together.

Duplicate protection for closing, layered:
1. The enquiry row is locked (``SELECT ... FOR UPDATE``) and must still be open, so a repeat or
   concurrent close waits and then sees it closed — it returns the existing deal instead.
2. ``Deal.lead`` is a OneToOne (unique) column, so even a code path that skipped (1) cannot insert
   a second deal: the IntegrityError rolls the whole transaction back.
"""

from __future__ import annotations

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.followups.services import cancel_pending_in_transaction
from apps.leads.models import Activity, Lead, Stage
from apps.leads.services import LeadActionError, _touch

from .models import Deal, LostReason, Payment
from .money import format_money
from .selectors import balance_of

STALE = "This enquiry changed after you opened it, so nothing was saved. Check the latest details and try again."


class AlreadyClosed(LeadActionError):
    """Raised when the enquiry is already closed; carries the existing deal (if won)."""

    def __init__(self, message, deal=None):
        super().__init__(message)
        self.deal = deal


def _closed_stage(lead: Lead, kind: str, key: str | None = None) -> Stage:
    stages = lead.pipeline.stages.filter(kind=kind, is_active=True).order_by("position", "id")
    stage = stages.filter(key=key).first() if key else None
    stage = stage or stages.first()
    if stage is None:
        raise LeadActionError(f"This pipeline has no active '{kind}' stage. Ask the owner to check Pipelines.")
    return stage


def lock_open_lead(scoped_leads, lead_id: int, expected_version: str | None = None) -> Lead:
    lead = scoped_leads.select_for_update().filter(pk=lead_id).first()
    if lead is None:
        raise LeadActionError("This enquiry is not available to you.")
    if lead.status != Lead.Status.OPEN:
        raise AlreadyClosed("This enquiry is already closed.", deal=Deal.objects.filter(lead=lead).first())
    if expected_version and expected_version != lead.updated_at.isoformat():
        raise LeadActionError(STALE)
    return lead


def close_won_in_transaction(request, lead: Lead, *, amount, won_on, notes="", stage_key=None) -> Deal:
    """Shared deal-closing step (also used by travel Confirm Booking). Caller holds the lead lock."""
    now = timezone.now()
    deal = Deal.objects.create(
        lead=lead,
        customer_id=lead.customer_id,
        branch_id=lead.branch_id,
        assigned_to_id=lead.assigned_to_id,
        amount=amount,
        currency="INR",
        won_on=won_on,
        notes=notes,
        closed_by=request.user,
    )
    old_stage = lead.stage.name
    lead.stage = _closed_stage(lead, Stage.Kind.WON, stage_key)
    lead.status = Lead.Status.WON
    lead.closed_at = now
    _touch(lead, now)
    lead.save(update_fields=["stage", "status", "closed_at", "last_activity_at", "updated_at"])
    cancel_pending_in_transaction(request, lead, reason="Enquiry closed as won")
    Activity.objects.create(
        lead=lead,
        kind=Activity.Kind.WON,
        actor=request.user,
        body=notes,
        data={"amount": str(amount), "from": old_stage, "to": lead.stage.name, "deal": deal.pk},
    )
    record_event(
        request,
        "deal.won",
        target=lead,
        branch=lead.branch,
        changes={"amount": [None, str(amount)], "won_on": [None, str(won_on)], "deal": [None, deal.pk]},
    )
    return deal


def close_won(request, scoped_leads, lead_id: int, *, amount, won_on, notes="", expected_version=None) -> Deal:
    try:
        with transaction.atomic():
            lead = lock_open_lead(scoped_leads, lead_id, expected_version)
            if lead.pipeline.is_travel:
                raise LeadActionError("Use “Confirm booking” for Tour & Travel enquiries.")
            return close_won_in_transaction(request, lead, amount=amount, won_on=won_on, notes=notes)
    except IntegrityError as exc:  # unique deal per lead — a concurrent close won the race
        existing = Deal.objects.filter(lead_id=lead_id).first()
        if existing:
            raise AlreadyClosed("This enquiry was already closed as won.", deal=existing) from exc
        raise


def close_lost(request, scoped_leads, lead_id: int, *, reason, notes="", expected_version=None) -> Lead:
    with transaction.atomic():
        lead = lock_open_lead(scoped_leads, lead_id, expected_version)
        now = timezone.now()
        old_stage = lead.stage.name
        lead.stage = _closed_stage(lead, Stage.Kind.LOST)
        lead.status = Lead.Status.LOST
        lead.closed_at = now
        _touch(lead, now)
        lead.save(update_fields=["stage", "status", "closed_at", "last_activity_at", "updated_at"])
        cancel_pending_in_transaction(request, lead, reason="Enquiry closed as lost")
        label = LostReason(reason).label
        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.LOST,
            actor=request.user,
            body=notes,
            data={"reason": reason, "reason_label": label, "from": old_stage},
        )
        record_event(request, "lead.lost", target=lead, branch=lead.branch, changes={"reason": [None, label]})
    return lead


def reopen_lost(request, scoped_leads, lead_id: int, expected_version=None) -> Lead:
    """Owner/manager only (checked in the view). Won enquiries cannot be reopened — cancel the deal instead."""
    from apps.leads.services import first_open_stage
    from apps.travel.models import TravelCancellation, TravelInvoice

    with transaction.atomic():
        lead = scoped_leads.select_for_update().filter(pk=lead_id).first()
        if lead is None:
            raise LeadActionError("This enquiry is not available to you.")
        if lead.status != Lead.Status.LOST:
            raise LeadActionError("Only lost enquiries can be reopened.")
        if lead.pipeline.is_travel and TravelCancellation.objects.filter(lead=lead).exists():
            raise LeadActionError("Cancelled travel enquiries remain closed. Create a new enquiry for a new trip.")
        if lead.pipeline.is_travel and TravelInvoice.objects.filter(lead=lead).exists():
            raise LeadActionError("This closed enquiry has an issued invoice. Create a new enquiry for a new trip.")
        if expected_version and expected_version != lead.updated_at.isoformat():
            raise LeadActionError(STALE)
        lead.stage = first_open_stage(lead.pipeline)
        lead.status = Lead.Status.OPEN
        lead.closed_at = None
        _touch(lead)
        lead.save(update_fields=["stage", "status", "closed_at", "last_activity_at", "updated_at"])
        Activity.objects.create(
            lead=lead, kind=Activity.Kind.REOPENED, actor=request.user, data={"to": lead.stage.name}
        )
        record_event(request, "lead.reopened", target=lead, branch=lead.branch)
    return lead


# ---------------------------------------------------------------- payments


def _lock_deal(scoped_deals, deal_id: int) -> Deal:
    """Lock the enquiry row first, then the deal row — the same order every closing/booking path
    uses — so concurrent payment, void, cancel and complete actions queue instead of deadlocking."""
    lead_id = scoped_deals.filter(pk=deal_id).values_list("lead_id", flat=True).first()
    if lead_id is None:
        raise LeadActionError("This sale is not available to you.")
    lead = Lead.objects.select_for_update().get(pk=lead_id)
    deal = Deal.objects.select_for_update().get(pk=deal_id)
    deal.lead = lead
    return deal


def _razorpay_reserved_amount(deal) -> Decimal:
    from apps.integrations import services as integration_services

    try:
        return integration_services.razorpay_reserved_amount(deal, lock=True)
    except integration_services.RazorpayReconciliationError as exc:
        raise LeadActionError(str(exc)) from exc


def record_payment(
    request, scoped_deals, deal_id: int, *, amount, received_on, method, reference="", note="", token=None
):
    """Add a payment entry. Refuses overpayment (more than the pending balance) and payments on
    cancelled deals. A repeated submit with the same token returns the first entry."""
    if token:
        existing = Payment.objects.filter(creation_token=token, recorded_by=request.user, deal_id=deal_id).first()
        if existing:
            return existing, False
    try:
        with transaction.atomic():
            deal = _lock_deal(scoped_deals, deal_id)
            if not deal.is_active:
                raise LeadActionError("This sale is cancelled; payments cannot be added.")
            _, pending = balance_of(deal)
            reserved = _razorpay_reserved_amount(deal)
            available = max(pending - reserved, Decimal("0.00"))
            if amount > available:
                if reserved:
                    raise LeadActionError(
                        f"Outstanding payment links reserve part of the balance "
                        f"({format_money(available)} is available). Release a link reservation first."
                    )
                raise LeadActionError(f"Amount is more than the pending balance ({format_money(pending)}).")
            payment = Payment.objects.create(
                deal=deal,
                amount=amount,
                received_on=received_on,
                method=method,
                reference=reference,
                note=note,
                recorded_by=request.user,
                creation_token=token,
            )
            lead = deal.lead
            _touch(lead)
            lead.save(update_fields=["last_activity_at", "updated_at"])
            Activity.objects.create(
                lead=lead,
                kind=Activity.Kind.PAYMENT,
                actor=request.user,
                data={"amount": str(amount), "method": payment.get_method_display(), "pending": str(pending - amount)},
            )
            record_event(
                request,
                "payment.recorded",
                target=lead,
                branch=lead.branch,
                changes={
                    "amount": [None, str(amount)],
                    "received_on": [None, str(received_on)],
                    "payment": [None, payment.pk],
                },
            )
    except IntegrityError as exc:
        existing = (
            Payment.objects.filter(creation_token=token, recorded_by=request.user, deal_id=deal_id).first()
            if token
            else None
        )
        if existing:
            return existing, False
        raise LeadActionError("This payment form was already used. Reload the page and try again.") from exc
    return payment, True


def void_payment(request, scoped_deals, payment_id: int, *, reason: str) -> Payment:
    """Owner/manager only (checked in the view). The entry stays in history, marked void."""
    from apps.travel.models import TravelRefund

    with transaction.atomic():
        deal_id = (
            Payment.objects.filter(pk=payment_id, deal__in=scoped_deals.values("pk"))
            .values_list("deal_id", flat=True)
            .first()
        )
        if deal_id is None:
            raise LeadActionError("This payment is not available to you.")
        deal = _lock_deal(scoped_deals, deal_id)  # lead → deal, then the payment row
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.is_void:
            raise LeadActionError("This payment entry is already void.")
        if not deal.is_active:
            refund = TravelRefund.objects.filter(
                cancellation__lead_id=deal.lead_id,
                status__in=(TravelRefund.Status.PENDING, TravelRefund.Status.APPROVED, TravelRefund.Status.PAID),
            ).first()
            if refund and balance_of(deal)[0] - payment.amount < refund.amount:
                raise LeadActionError("Voiding this payment would leave the recorded refund above payments received.")
        payment.is_void = True
        payment.voided_at = timezone.now()
        payment.voided_by = request.user
        payment.void_reason = reason
        payment.save(update_fields=["is_void", "voided_at", "voided_by", "void_reason"])
        lead = deal.lead
        _touch(lead)
        lead.save(update_fields=["last_activity_at", "updated_at"])
        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.PAYMENT_VOID,
            actor=request.user,
            body=reason,
            data={"amount": str(payment.amount)},
        )
        record_event(
            request,
            "payment.voided",
            target=lead,
            branch=lead.branch,
            changes={"payment": [payment.pk, None], "amount": [str(payment.amount), None], "reason": [None, reason]},
        )
    return payment


def cancel_deal_in_transaction(request, deal: Deal, reason: str) -> Deal:
    """Mark a deal cancelled. Payment entries are kept untouched. Caller holds the deal lock."""
    if _razorpay_reserved_amount(deal):
        raise LeadActionError("Release all outstanding Razorpay payment-link reservations before cancelling.")
    deal.status = Deal.Status.CANCELLED
    deal.cancelled_at = timezone.now()
    deal.cancelled_by = request.user
    deal.cancel_reason = reason
    deal.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancel_reason"])
    record_event(
        request,
        "deal.cancelled",
        target=deal.lead,
        branch=deal.lead.branch,
        changes={"status": ["active", "cancelled"], "reason": [None, reason]},
    )
    return deal


def cancel_sale(request, scoped_deals, deal_id: int, *, reason: str) -> Deal:
    """Owner/manager only (checked in the view). For non-travel sales; travel uses cancel_booking.
    The deal and all payment entries are kept; only the status changes."""
    with transaction.atomic():
        deal = _lock_deal(scoped_deals, deal_id)
        if deal.lead.pipeline.is_travel:
            raise LeadActionError("Cancel Tour & Travel sales through “Cancel booking”.")
        if not deal.is_active:
            raise LeadActionError("This sale is already cancelled.")
        cancel_deal_in_transaction(request, deal, reason)
        lead = deal.lead
        _touch(lead)
        lead.save(update_fields=["last_activity_at", "updated_at"])
        Activity.objects.create(
            lead=lead, kind=Activity.Kind.BOOKING, actor=request.user, body=reason, data={"status": "Sale cancelled"}
        )
    return deal


def correct_amount(request, scoped_deals, deal_id: int, *, amount, reason: str) -> Deal:
    """Owner/manager only. Fix a mistyped sale/package amount; never below what was already received."""
    from apps.travel.models import TravelInvoice

    with transaction.atomic():
        deal = _lock_deal(scoped_deals, deal_id)
        if not deal.is_active:
            raise LeadActionError("This sale is cancelled; its amount cannot be changed.")
        received, _ = balance_of(deal)
        if amount < received:
            raise LeadActionError(
                f"The amount cannot be less than what was already received ({format_money(received)})."
            )
        old = deal.amount
        if amount == old:
            return deal
        if TravelInvoice.objects.filter(lead_id=deal.lead_id).exists():
            raise LeadActionError("The booking price is fixed by its issued invoice.")
        reserved = _razorpay_reserved_amount(deal)
        if amount - received < reserved:
            raise LeadActionError(
                "The corrected amount cannot be less than payments received plus outstanding payment-link "
                "reservations. Release a link reservation first."
            )
        deal.amount = amount
        deal.save(update_fields=["amount"])
        lead = deal.lead
        _touch(lead)
        lead.save(update_fields=["last_activity_at", "updated_at"])
        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.EDITED,
            actor=request.user,
            body=reason,
            data={"fields": ["amount"], "from": str(old), "to": str(amount)},
        )
        record_event(
            request,
            "deal.amount_corrected",
            target=lead,
            branch=lead.branch,
            changes={"amount": [str(old), str(amount)], "reason": [None, reason]},
        )
    return deal
