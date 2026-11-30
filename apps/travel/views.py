from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.assignment import can_reassign
from apps.accounts.permissions import manager_or_owner_required, owner_required
from apps.audit.services import record_event
from apps.leads.selectors import leads_for
from apps.leads.services import LeadActionError
from apps.sales.forms import ReasonForm
from apps.sales.services import AlreadyClosed

from . import booking_services
from .forms import BookingForm, DestinationForm, TravelPackageForm
from .models import Destination, TravelPackage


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


@manager_or_owner_required
def destination_list(request):
    destinations = Destination.objects.filter(is_active=True).order_by("country", "state", "name")
    return render(request, "travel/destination_list.html", {"destinations": destinations})


@owner_required
@require_http_methods(["GET", "POST"])
def destination_create(request):
    form = DestinationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                destination = form.save()
                record_event(request, "travel.destination_created", target=destination, branch=None)
        except IntegrityError:
            form.add_error("code", "A destination with this code already exists.")
            return render(request, "travel/destination_form.html", {"form": form})
        messages.success(request, f"Destination {destination.name} created.")
        return redirect("travel:destination_list")
    return render(request, "travel/destination_form.html", {"form": form})


@manager_or_owner_required
def package_list(request):
    packages = TravelPackage.objects.filter(is_active=True).select_related("destination").order_by("name")
    return render(request, "travel/package_list.html", {"packages": packages})


@owner_required
@require_http_methods(["GET", "POST"])
def package_create(request):
    form = TravelPackageForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                package = form.save()
                record_event(request, "travel.package_created", target=package, branch=None)
        except IntegrityError:
            form.add_error("code", "A package with this code already exists.")
            return render(request, "travel/package_form.html", {"form": form})
        messages.success(request, f"Package {package.name} created.")
        return redirect("travel:package_list")
    return render(request, "travel/package_form.html", {"form": form})
