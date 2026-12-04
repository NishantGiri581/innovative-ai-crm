"""Tour & Travel booking lifecycle: confirm (closes the enquiry as won), complete, cancel."""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.assignment import can_reassign
from apps.audit.services import record_event
from apps.followups.services import cancel_pending_in_transaction
from apps.leads.models import Activity, Lead, Stage
from apps.leads.services import LeadActionError, _touch
from apps.sales.models import Deal, LostReason
from apps.sales.services import (
    AlreadyClosed,
    cancel_deal_in_transaction,
    close_lost,
    close_won_in_transaction,
    lock_open_lead,
)

from .models import HotelReservation, ManualTravelService, TravelBooking, TravelCancellation, TravelInvoice
from .refunds import create_refund, validate_amounts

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
            invoice = TravelInvoice.objects.filter(lead=lead).only("total").first()
            if invoice and invoice.total != amount:
                raise LeadActionError("The booking amount must match this enquiry's issued invoice exactly.")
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


def _lock_trip(scoped_leads, lead_id):
    lead = scoped_leads.select_for_update(of=("self",)).filter(pk=lead_id, pipeline__preset="travel").first()
    if lead is None:
        raise LeadActionError("This enquiry is not available to you.")
    booking = TravelBooking.objects.select_for_update(of=("self",)).filter(deal__lead=lead).first()
    deal = Deal.objects.select_for_update().filter(lead=lead).first()
    if deal:
        deal.lead = lead
    return lead, booking, deal


def complete_trip(request, scoped_leads, lead_id: int) -> TravelBooking:
    with transaction.atomic():
        lead, booking, deal = _lock_trip(scoped_leads, lead_id)
        if booking is None or booking.status != TravelBooking.Status.CONFIRMED or not deal.is_active:
            raise LeadActionError("Only confirmed bookings can be marked completed.")
        today, now = timezone.localdate(), timezone.now()
        if booking.trip_end >= today:
            raise LeadActionError("A trip can be marked completed only after its confirmed end date.")
        hotels = booking.hotel_reservations.filter(status=HotelReservation.Status.CONFIRMED)
        services = lead.manual_travel_services.filter(status=ManualTravelService.Status.CONFIRMED)
        if (
            hotels.filter(check_out__gte=today).exists()
            or services.filter(Q(ends_at__gt=now) | Q(ends_at__isnull=True, starts_at__gt=now)).exists()
        ):
            raise LeadActionError("A confirmed reservation is still scheduled in the future.")
        hotel_count = hotels.update(status=HotelReservation.Status.COMPLETED, updated_at=now)
        service_count = services.update(status=ManualTravelService.Status.COMPLETED, updated_at=now)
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
            changes={"status": ["confirmed", "completed"], "hotels": hotel_count, "services": service_count},
        )
    return booking


def cancel_booking(request, scoped_leads, lead_id: int, *, reason, supplier_penalty=None, eligible_amount=None):
    """Close an open enquiry or cancel its active sale and the outstanding reservations together."""
    if not can_reassign(request.user):
        raise LeadActionError("Cancellation requires an owner or manager.")
    with transaction.atomic():
        lead, booking, deal = _lock_trip(scoped_leads, lead_id)
        previous = TravelCancellation.objects.filter(lead=lead).first()
        if previous:
            return previous
        reason = reason.strip()
        if not reason or len(reason) > 200:
            raise LeadActionError("Enter a cancellation reason of up to 200 characters.")
        if booking and booking.status == TravelBooking.Status.COMPLETED:
            raise LeadActionError("A completed trip cannot be cancelled.")
        if (deal and not deal.is_active) or (booking and booking.status != TravelBooking.Status.CONFIRMED):
            raise LeadActionError("This trip is already cancelled.")
        if deal is None and not lead.is_open:
            raise LeadActionError("Only open enquiries and active sales can be cancelled.")
        validate_amounts(deal, supplier_penalty=supplier_penalty, eligible_amount=eligible_amount)
        if deal:
            cancel_deal_in_transaction(request, deal, reason)
            cancel_pending_in_transaction(request, lead, reason="Travel cancelled")
            _touch(lead)
            lead.save(update_fields=["last_activity_at", "updated_at"])
        else:
            close_lost(request, scoped_leads, lead.pk, reason=LostReason.OTHER, notes=reason)

        now = timezone.now()
        hotel_count = 0
        if booking:
            booking.status = TravelBooking.Status.CANCELLED
            booking.save(update_fields=["status", "updated_at"])
            hotel_count = booking.hotel_reservations.filter(
                status__in=[
                    HotelReservation.Status.REQUESTED,
                    HotelReservation.Status.PENDING,
                    HotelReservation.Status.CONFIRMED,
                ]
            ).update(status=HotelReservation.Status.CANCELLED, updated_at=now)
        service_count = lead.manual_travel_services.filter(
            status__in=[
                ManualTravelService.Status.DRAFT,
                ManualTravelService.Status.REQUESTED,
                ManualTravelService.Status.CONFIRMED,
            ]
        ).update(status=ManualTravelService.Status.CANCELLED, updated_at=now, cancel_reason=reason)
        cancellation = TravelCancellation.objects.create(
            lead=lead,
            reason=reason,
            supplier_penalty=supplier_penalty,
            eligible_amount=eligible_amount,
            cancelled_by=request.user,
        )
        create_refund(request, cancellation)
        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.BOOKING,
            actor=request.user,
            body=reason,
            data={"status": "Booking cancelled" if booking else "Travel enquiry cancelled"},
        )
        record_event(
            request,
            "travel.booking_cancelled",
            target=lead,
            branch=lead.branch,
            changes={
                "cancellation": cancellation.pk,
                "reason": [None, reason],
                "hotels": hotel_count,
                "services": service_count,
                "supplier_penalty": None if supplier_penalty is None else str(supplier_penalty),
                "eligible_amount": None if eligible_amount is None else str(eligible_amount),
            },
        )
        return cancellation
