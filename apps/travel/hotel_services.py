from django.db import transaction

from apps.audit.services import model_changes, record_event
from apps.leads.services import LeadActionError

from .models import HotelReservation, TravelBooking

EDIT_FIELDS = [
    "hotel_name",
    "supplier",
    "location",
    "room_category",
    "rooms",
    "occupants",
    "check_in",
    "check_out",
    "meals",
    "reference_number",
    "status",
    "confirmation_basis",
]

STATUS_TRANSITIONS = {
    HotelReservation.Status.REQUESTED: {
        HotelReservation.Status.REQUESTED,
        HotelReservation.Status.PENDING,
        HotelReservation.Status.CONFIRMED,
        HotelReservation.Status.CANCELLED,
    },
    HotelReservation.Status.PENDING: {
        HotelReservation.Status.PENDING,
        HotelReservation.Status.CONFIRMED,
        HotelReservation.Status.CANCELLED,
    },
    HotelReservation.Status.CONFIRMED: {
        HotelReservation.Status.CONFIRMED,
        HotelReservation.Status.CANCELLED,
        HotelReservation.Status.COMPLETED,
    },
}


@transaction.atomic
def create_reservation(request, booking, form) -> HotelReservation:
    locked_booking = TravelBooking.objects.select_for_update(of=("self",)).select_related("deal").get(pk=booking.pk)
    if locked_booking.status != TravelBooking.Status.CONFIRMED:
        raise LeadActionError("Hotel reservations can only be added to an active confirmed booking.")
    reservation = form.save(commit=False)
    reservation.booking = locked_booking
    reservation.created_by = request.user
    reservation.save()
    changes = model_changes(dict.fromkeys(EDIT_FIELDS), reservation, EDIT_FIELDS)
    record_event(
        request,
        "travel.hotel_reservation_created",
        target=reservation,
        branch=locked_booking.deal.branch,
        changes=changes,
    )
    return reservation


@transaction.atomic
def update_reservation(request, reservation, form) -> HotelReservation:
    booking = TravelBooking.objects.select_for_update().get(pk=reservation.booking_id)
    if booking.status != TravelBooking.Status.CONFIRMED:
        raise LeadActionError("Hotel reservations are read-only after cancellation or trip completion.")
    current = (
        HotelReservation.objects.select_for_update(of=("self",)).select_related("booking__deal").get(pk=reservation.pk)
    )
    if current.status in (HotelReservation.Status.CANCELLED, HotelReservation.Status.COMPLETED):
        raise LeadActionError("Cancelled and completed hotel reservations are kept as read-only history.")
    if form.cleaned_data["status"] not in STATUS_TRANSITIONS[current.status]:
        raise LeadActionError("That hotel reservation status cannot move backwards.")

    before = {field: getattr(current, field) for field in EDIT_FIELDS}
    for field in EDIT_FIELDS:
        setattr(current, field, form.cleaned_data[field])
    changes = model_changes(before, current, EDIT_FIELDS)
    if not changes:
        return current
    current.save(update_fields=[*changes, "updated_at"])
    record_event(
        request,
        "travel.hotel_reservation_updated",
        target=current,
        branch=current.booking.deal.branch,
        changes=changes,
    )
    return current
