"""Tour & Travel booking lifecycle: confirm (closes the enquiry as won), complete, cancel."""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.leads.models import Activity, Lead, Stage
from apps.leads.services import LeadActionError, _touch
from apps.sales.models import Deal
from apps.sales.services import AlreadyClosed, cancel_deal_in_transaction, close_won_in_transaction, lock_open_lead

from .models import TravelBooking

CONFIRMED_KEY = "booking_confirmed"
COMPLETED_KEY = "trip_completed"


def _reference_for(lead: Lead, won_on) -> str:
    return f"TRV{won_on:%y%m}-{lead.pk:05d}"


def confirm_booking(
    request,
    scoped_leads,
    lead_id: int,
    *,
    amount,
    trip_start,
    trip_end,
    travellers,
    won_on,
    reference="",
    notes="",
    expected_version=None,
) -> TravelBooking:
    """Confirm the booking and close the travel enquiry as won — deal, booking, enquiry stage,
    timeline and audit in one transaction. One booking per enquiry is enforced by the database
    (Deal.lead and TravelBooking.deal are both one-to-one)."""
    try:
        with transaction.atomic():
            lead = lock_open_lead(scoped_leads, lead_id, expected_version)
            if not lead.pipeline.is_travel:
                raise LeadActionError("Bookings are for Tour & Travel enquiries.")
            travel = getattr(lead, "travel", None)
            deal = close_won_in_transaction(
                request, lead, amount=amount, won_on=won_on, notes=notes, stage_key=CONFIRMED_KEY
            )
            booking = TravelBooking.objects.create(
                deal=deal,
                reference=reference or _reference_for(lead, won_on),
                destination=(travel.destination if travel else (lead.requirement or "Trip"))[:120],
                trip_start=trip_start,
                trip_end=trip_end,
                travellers=travellers,
            )
            record_event(
                request,
                "travel.booking_confirmed",
                target=lead,
                branch=lead.branch,
                changes={
                    "reference": [None, booking.reference],
                    "amount": [None, str(amount)],
                    "trip": [None, f"{trip_start} – {trip_end}"],
                },
            )
            return booking
    except IntegrityError as exc:
        existing = TravelBooking.objects.filter(deal__lead_id=lead_id).first()
        if existing:
            raise AlreadyClosed("This booking was already confirmed.", deal=existing.deal) from exc
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint == "booking_reference_unique_ci":
            raise LeadActionError("That booking reference is already used. Choose another one.") from exc
        raise


def _lock_booking(scoped_leads, lead_id: int) -> tuple[Lead, TravelBooking]:
    lead = scoped_leads.select_for_update().filter(pk=lead_id).first()
    if lead is None:
        raise LeadActionError("This enquiry is not available to you.")
    booking = (
        TravelBooking.objects.select_for_update(of=("self",)).select_related("deal").filter(deal__lead=lead).first()
    )
    if booking is None:
        raise LeadActionError("This enquiry has no booking.")
    Deal.objects.select_for_update().filter(pk=booking.deal_id).first()
    return lead, booking


def complete_trip(request, scoped_leads, lead_id: int) -> TravelBooking:
    with transaction.atomic():
        lead, booking = _lock_booking(scoped_leads, lead_id)
        if booking.status != TravelBooking.Status.CONFIRMED:
            raise LeadActionError("Only confirmed bookings can be marked completed.")
        if booking.trip_start > timezone.localdate():
            raise LeadActionError("A trip can be marked completed only after it has started.")
        booking.status = TravelBooking.Status.COMPLETED
        booking.save(update_fields=["status", "updated_at"])
        stage = lead.pipeline.stages.filter(key=COMPLETED_KEY, kind=Stage.Kind.WON, is_active=True).first()
        if stage:
            lead.stage = stage
        _touch(lead)
        lead.save(update_fields=["stage", "last_activity_at", "updated_at"])
        Activity.objects.create(
            lead=lead, kind=Activity.Kind.BOOKING, actor=request.user, data={"status": "Trip completed"}
        )
        record_event(
            request,
            "travel.trip_completed",
            target=lead,
            branch=lead.branch,
            changes={"status": ["confirmed", "completed"]},
        )
    return booking


def cancel_booking(request, scoped_leads, lead_id: int, *, reason: str) -> TravelBooking:
    """Owner/manager only (checked in the view). Keeps the booking, deal and every payment entry;
    only statuses change. The enquiry stays 'won' in history; reports exclude cancelled deals."""
    with transaction.atomic():
        lead, booking = _lock_booking(scoped_leads, lead_id)
        if booking.status == TravelBooking.Status.CANCELLED:
            raise LeadActionError("This booking is already cancelled.")
        if booking.status == TravelBooking.Status.COMPLETED:
            raise LeadActionError("A completed trip cannot be cancelled.")
        old = booking.status
        booking.status = TravelBooking.Status.CANCELLED
        booking.save(update_fields=["status", "updated_at"])
        cancel_deal_in_transaction(request, booking.deal, reason)
        _touch(lead)
        lead.save(update_fields=["last_activity_at", "updated_at"])
        Activity.objects.create(
            lead=lead, kind=Activity.Kind.BOOKING, actor=request.user, body=reason, data={"status": "Booking cancelled"}
        )
        record_event(
            request,
            "travel.booking_cancelled",
            target=lead,
            branch=lead.branch,
            changes={"status": [old, "cancelled"], "reason": [None, reason]},
        )
    return booking
