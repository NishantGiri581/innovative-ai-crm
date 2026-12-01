from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.assignment import can_reassign
from apps.leads.selectors import leads_for
from apps.leads.services import LeadActionError
from apps.sales.forms import ReasonForm
from apps.sales.services import AlreadyClosed

from . import booking_services, hotel_services
from .forms import BookingForm, HotelReservationForm
from .models import HotelReservation, TravelBooking


def _lead(request, pk):
    return get_object_or_404(
        leads_for(request.user).select_related("customer", "pipeline", "stage", "branch", "assigned_to", "travel"),
        pk=pk,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def confirm_booking(request, pk):
    lead = _lead(request, pk)
    if not lead.pipeline.is_travel:
        raise Http404
    if not lead.is_open:
        messages.info(request, "This enquiry is already closed.")
        return redirect("leads:detail", pk=pk)
    form = BookingForm(request.POST or None, lead=lead)
    if request.method == "POST" and form.is_valid():
        cd = form.cleaned_data
        try:
            booking = booking_services.confirm_booking(
                request,
                leads_for(request.user),
                pk,
                amount=cd["amount"],
                trip_start=cd["trip_start"],
                trip_end=cd["trip_end"],
                travellers=cd["travellers"],
                won_on=cd["won_on"],
                reference=cd["reference"],
                notes=cd["notes"],
                expected_version=cd.get("lead_version") or None,
            )
        except AlreadyClosed as exc:
            messages.info(
                request, "This booking was already confirmed." if exc.deal else "This enquiry is already closed."
            )
        except LeadActionError as exc:
            messages.error(request, str(exc))
            return render(request, "travel/confirm_booking.html", {"lead": lead, "form": form})
        else:
            messages.success(request, f"Booking {booking.reference} confirmed. Record the advance payment below.")
        return redirect("leads:detail", pk=pk)
    return render(request, "travel/confirm_booking.html", {"lead": lead, "form": form})


@login_required
@require_POST
def complete_trip(request, pk):
    _lead(request, pk)
    try:
        booking_services.complete_trip(request, leads_for(request.user), pk)
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Trip marked as completed.")
    return redirect("leads:detail", pk=pk)


@login_required
@require_POST
def cancel_booking(request, pk):
    if not can_reassign(request.user):
        raise Http404
    _lead(request, pk)
    form = ReasonForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Give a reason for cancelling the booking.")
        return redirect("leads:detail", pk=pk)
    try:
        booking_services.cancel_booking(request, leads_for(request.user), pk, reason=form.cleaned_data["reason"])
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Booking cancelled. Its history and payment entries are kept.")
    return redirect("leads:detail", pk=pk)


def _reservation(request, pk):
    return get_object_or_404(
        HotelReservation.objects.select_related("booking__deal__lead", "booking__deal__branch").filter(
            booking__deal__lead__in=leads_for(request.user)
        ),
        pk=pk,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def hotel_add(request, pk):
    lead = _lead(request, pk)
    booking = get_object_or_404(
        TravelBooking.objects.select_related("deal"), deal__lead=lead, status=TravelBooking.Status.CONFIRMED
    )
    form = HotelReservationForm(request.POST or None, booking=booking)
    if request.method == "POST" and form.is_valid():
        try:
            hotel_services.create_reservation(request, booking, form)
        except LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Hotel reservation recorded. No availability check was performed.")
        return redirect("leads:detail", pk=lead.pk)
    return render(request, "travel/hotel_reservation_form.html", {"lead": lead, "booking": booking, "form": form})


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def hotel_edit(request, pk):
    reservation = _reservation(request, pk)
    lead = reservation.booking.deal.lead
    if reservation.status in (HotelReservation.Status.CANCELLED, HotelReservation.Status.COMPLETED):
        messages.info(request, "Cancelled and completed hotel reservations are kept as read-only history.")
        return redirect("leads:detail", pk=lead.pk)
    form = HotelReservationForm(request.POST or None, instance=reservation, booking=reservation.booking)
    if request.method == "POST" and form.is_valid():
        try:
            hotel_services.update_reservation(request, reservation, form)
        except LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Hotel reservation updated.")
        return redirect("leads:detail", pk=lead.pk)
    return render(
        request,
        "travel/hotel_reservation_form.html",
        {"lead": lead, "booking": reservation.booking, "reservation": reservation, "form": form},
    )
