from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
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
from .forms import (
    BookingForm,
    DestinationForm,
    FixedDepartureForm,
    GroupTourForm,
    ItineraryDayForm,
    ItineraryRevisionForm,
    QuotationForm,
    QuotationRevisionForm,
    TravelPackageForm,
)
from .models import Destination, FixedDeparture, GroupTour, ItineraryRevision, Quotation, TravelPackage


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


@manager_or_owner_required
def departure_list(request):
    departures = FixedDeparture.objects.select_related("package", "package__destination", "group_tour").order_by(
        "departure_date", "code"
    )
    page = Paginator(departures, 25).get_page(request.GET.get("page"))
    return render(request, "travel/departure_list.html", {"departures": page.object_list, "page": page})


@owner_required
@require_http_methods(["GET", "POST"])
def departure_create(request):
    form = FixedDepartureForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                departure = form.save()
                record_event(request, "travel.fixed_departure_created", target=departure, branch=None)
        except IntegrityError:
            form.add_error("code", "A fixed departure with this code already exists.")
            return render(request, "travel/departure_form.html", {"form": form})
        messages.success(request, f"Fixed departure {departure.code} created.")
        return redirect("travel:departure_list")
    return render(request, "travel/departure_form.html", {"form": form})


@owner_required
@require_http_methods(["GET", "POST"])
def group_tour_create(request):
    form = GroupTourForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                tour = form.save()
                record_event(request, "travel.group_tour_created", target=tour, branch=None)
        except IntegrityError:
            form.add_error(None, "That departure already has a group tour or the reference is duplicated.")
            return render(request, "travel/group_tour_form.html", {"form": form})
        messages.success(request, f"Group tour {tour.reference} created.")
        return redirect("travel:departure_list")
    return render(request, "travel/group_tour_form.html", {"form": form})


@owner_required
@require_POST
def group_tour_confirm(request, pk):
    with transaction.atomic():
        tour = GroupTour.objects.select_for_update().filter(pk=pk).first()
        if tour is None:
            raise Http404
        departure = FixedDeparture.objects.select_for_update().get(pk=tour.fixed_departure_id)
        if departure.status != FixedDeparture.Status.OPEN:
            messages.error(
                request, "A group tour cannot be confirmed while its fixed departure is closed or cancelled."
            )
            return redirect("travel:departure_list")
        if tour.status != GroupTour.Status.PLANNING:
            messages.error(request, "Only a planning group tour can be confirmed.")
            return redirect("travel:departure_list")
        tour.status = GroupTour.Status.CONFIRMED
        tour.save(update_fields=["status", "updated_at"])
        record_event(request, "travel.group_tour_confirmed", target=tour, branch=None)
    messages.success(request, f"Group tour {tour.reference} confirmed.")
    return redirect("travel:departure_list")


@owner_required
@require_POST
def group_tour_complete(request, pk):
    with transaction.atomic():
        tour = GroupTour.objects.select_for_update().filter(pk=pk).first()
        if tour is None:
            raise Http404
        departure = FixedDeparture.objects.select_for_update().get(pk=tour.fixed_departure_id)
        if departure.status != FixedDeparture.Status.OPEN:
            messages.error(
                request, "A group tour cannot be completed while its fixed departure is closed or cancelled."
            )
            return redirect("travel:departure_list")
        if departure.return_date > timezone.localdate():
            messages.error(request, "A group tour can be completed only after the fixed departure ends.")
            return redirect("travel:departure_list")
        if tour.status != GroupTour.Status.CONFIRMED:
            messages.error(request, "Only a confirmed group tour can be completed.")
            return redirect("travel:departure_list")
        tour.status = GroupTour.Status.COMPLETED
        tour.save(update_fields=["status", "updated_at"])
        record_event(request, "travel.group_tour_completed", target=tour, branch=None)
    messages.success(request, f"Group tour {tour.reference} completed.")
    return redirect("travel:departure_list")


@login_required
@require_http_methods(["GET", "POST"])
def itinerary_create(request, pk):
    lead = get_object_or_404(
        leads_for(request.user).select_related("pipeline", "branch", "travel"),
        pk=pk,
    )
    form = ItineraryRevisionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            from . import services as travel_services

            revision = travel_services.create_itinerary_revision(
                request,
                leads_for(request.user),
                pk,
                title=form.cleaned_data["title"],
                notes=form.cleaned_data["notes"],
            )
        except LeadActionError as exc:
            messages.error(request, str(exc))
            return redirect("leads:detail", pk=pk)
        messages.success(request, f"Itinerary v{revision.version} created.")
        return redirect("leads:detail", pk=pk)
    return render(request, "travel/itinerary_form.html", {"lead": lead, "form": form})


@login_required
@require_http_methods(["POST"])
def itinerary_new_revision(request, pk):
    get_object_or_404(leads_for(request.user).select_related("pipeline", "branch"), pk=pk)
    from . import services as travel_services

    try:
        revision = travel_services.create_itinerary_revision(
            request,
            leads_for(request.user),
            pk,
            title="Itinerary v0",
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Itinerary v{revision.version} created as a draft.")
    return redirect("leads:detail", pk=pk)


@login_required
@require_http_methods(["POST"])
def itinerary_share(request, pk):
    from . import services as travel_services

    revision = (
        ItineraryRevision.objects.select_related("lead")
        .filter(
            pk=pk,
            lead__in=leads_for(request.user),
        )
        .first()
    )
    if revision is None:
        raise Http404
    lead_id = revision.lead_id
    try:
        revision = travel_services.share_itinerary(request, pk, leads_for(request.user))
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Itinerary v{revision.version} shared with the customer.")
    return redirect("leads:detail", pk=lead_id)


@owner_required
@require_http_methods(["POST"])
def itinerary_finalize(request, pk):
    from . import services as travel_services

    revision = (
        ItineraryRevision.objects.select_related("lead")
        .filter(
            pk=pk,
            lead__in=leads_for(request.user),
        )
        .first()
    )
    if revision is None:
        raise Http404
    lead_id = revision.lead_id
    try:
        revision = travel_services.finalize_itinerary(request, pk, leads_for(request.user))
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Itinerary v{revision.version} finalized.")
    return redirect("leads:detail", pk=lead_id)


@login_required
@require_http_methods(["POST"])
def itinerary_day_save(request, pk):
    revision = (
        ItineraryRevision.objects.select_related("lead")
        .filter(
            pk=pk,
            lead__in=leads_for(request.user),
        )
        .first()
    )
    if revision is None:
        raise Http404
    lead_id = revision.lead_id
    form = ItineraryDayForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Check the itinerary day details.")
        return redirect("leads:detail", pk=lead_id)
    from . import services as travel_services

    try:
        day = travel_services.save_itinerary_day(
            request,
            pk,
            leads_for(request.user),
            form.cleaned_data,
        )
        lead_id = day.revision.lead_id
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Itinerary day saved.")
    return redirect("leads:detail", pk=lead_id)


@login_required
@require_http_methods(["GET", "POST"])
def quotation_create(request, pk):
    lead = get_object_or_404(
        leads_for(request.user).select_related("pipeline", "branch", "travel"),
        pk=pk,
    )
    form = QuotationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        from . import services as travel_services

        try:
            quotation = travel_services.create_quotation(
                request,
                leads_for(request.user),
                pk,
                form.cleaned_data,
            )
        except LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Quotation v{quotation.version} created.")
            return redirect("leads:detail", pk=pk)
    return render(request, "travel/quotation_form.html", {"lead": lead, "form": form})


@login_required
@require_http_methods(["GET", "POST"])
def quotation_edit(request, pk):
    quotation = get_object_or_404(
        Quotation.objects.select_related("lead", "lead__customer", "lead__travel"),
        pk=pk,
        lead__in=leads_for(request.user),
    )
    if quotation.status != Quotation.Status.DRAFT:
        messages.error(request, "Only draft quotations can be edited.")
        return redirect("leads:detail", pk=quotation.lead_id)
    initial = {
        field: getattr(quotation, field)
        for field in (
            "currency",
            "valid_until",
            "subtotal",
            "discount",
            "tax",
            "grand_total",
            "inclusions",
            "exclusions",
            "terms",
        )
    }
    form = QuotationForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        from . import services as travel_services

        try:
            travel_services.update_draft_quotation(
                request,
                pk,
                leads_for(request.user),
                form.cleaned_data,
            )
        except LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Quotation v{quotation.version} updated.")
            return redirect("leads:detail", pk=quotation.lead_id)
    return render(
        request,
        "travel/quotation_form.html",
        {"lead": quotation.lead, "form": form, "editing": True, "quotation": quotation},
    )


@login_required
@require_http_methods(["POST"])
def quotation_new_revision(request, pk):
    get_object_or_404(leads_for(request.user).select_related("pipeline", "branch"), pk=pk)
    form = QuotationRevisionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a valid quotation currency.")
        return redirect("leads:detail", pk=pk)
    from . import services as travel_services

    try:
        quotation = travel_services.copy_quotation(
            request,
            leads_for(request.user),
            pk,
            currency=form.cleaned_data["currency"],
            valid_until=form.cleaned_data["valid_until"],
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Quotation v{quotation.version} created as a draft.")
    return redirect("leads:detail", pk=pk)


def _quotation_redirect(request, quotation_id: int, action):
    from . import services as travel_services

    scoped = leads_for(request.user)
    try:
        quotation = action(request, quotation_id, scoped)
    except LeadActionError as exc:
        quotation = travel_services.scoped_quotation(quotation_id, scoped)
        if quotation is None:
            raise Http404 from exc
        messages.error(request, str(exc))
    else:
        return redirect("leads:detail", pk=quotation.lead_id)
    return redirect("leads:detail", pk=quotation.lead_id)


@login_required
@require_http_methods(["POST"])
def quotation_share(request, pk):
    from . import services as travel_services

    try:
        quotation = travel_services.share_quotation(request, pk, leads_for(request.user))
    except LeadActionError as exc:
        quotation = travel_services.scoped_quotation(pk, leads_for(request.user))
        if quotation is None:
            raise Http404 from exc
        messages.error(request, str(exc))
    else:
        messages.success(request, "Quotation marked as shared with the customer.")
    return redirect("leads:detail", pk=quotation.lead_id)


@manager_or_owner_required
@require_http_methods(["POST"])
def quotation_accept(request, pk):
    from . import services as travel_services

    approval_name = " ".join(request.POST.get("approval_name", "").split())
    if not approval_name:
        quotation = travel_services.scoped_quotation(pk, leads_for(request.user))
        if quotation is None:
            raise Http404
        messages.error(request, "Customer approval name is required.")
        return redirect("leads:detail", pk=quotation.lead_id)
    try:
        quotation = travel_services.accept_quotation(
            request,
            pk,
            leads_for(request.user),
            approval_name=approval_name,
        )
    except LeadActionError as exc:
        quotation = travel_services.scoped_quotation(pk, leads_for(request.user))
        if quotation is None:
            raise Http404 from exc
        messages.error(request, str(exc))
        return redirect("leads:detail", pk=quotation.lead_id)
    messages.success(request, f"Quotation v{quotation.version} accepted.")
    return redirect("leads:detail", pk=quotation.lead_id)


@login_required
@require_http_methods(["POST"])
def quotation_reject(request, pk):
    from . import services as travel_services

    reason = " ".join(request.POST.get("reason", "").split())
    if not reason:
        quotation = travel_services.scoped_quotation(pk, leads_for(request.user))
        if quotation is None:
            raise Http404
        messages.error(request, "A rejection reason is required.")
        return redirect("leads:detail", pk=quotation.lead_id)
    return _quotation_redirect(
        request,
        pk,
        lambda req, quotation_id, scoped: travel_services.reject_quotation(
            req,
            quotation_id,
            scoped,
            reason=reason,
        ),
    )


@manager_or_owner_required
@require_http_methods(["POST"])
def quotation_expire(request, pk):
    from . import services as travel_services

    return _quotation_redirect(request, pk, travel_services.expire_quotation)
