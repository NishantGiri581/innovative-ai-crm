from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Case, Q, Value, When
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods

from apps.audit.services import record_event
from apps.leads.models import Pipeline
from apps.leads.selectors import leads_for

from .manual_services import SUPPLIER_TYPES
from .models import (
    HotelReservation,
    ItineraryRevision,
    ManualTravelService,
    TravelBooking,
    TravelSupplier,
    VoucherVersion,
)
from .voucher_pdf import VoucherPDFError, render_voucher


class VoucherForm(forms.Form):
    previous_version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    source_version = forms.CharField(max_length=64, widget=forms.HiddenInput)
    itinerary = forms.ModelChoiceField(
        queryset=ItineraryRevision.objects.none(),
        required=False,
        empty_label="Reservation schedule only",
        help_text="Shared and final itineraries from this enquiry can be included.",
    )
    traveller_names = forms.CharField(
        required=False,
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional traveller names, one per line. Keep passport numbers and other IDs out of this field.",
    )
    cancellation_terms = forms.CharField(
        max_length=3000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Enter the actual terms for this reservation. Explain any terms still awaiting confirmation.",
    )

    def __init__(self, *args, lead, count, **kwargs):
        super().__init__(*args, **kwargs)
        self.count = count
        self.fields["itinerary"].queryset = lead.itinerary_revisions.filter(
            status__in=[ItineraryRevision.Status.SHARED, ItineraryRevision.Status.FINAL]
        )

    def clean_traveller_names(self):
        names = [line.strip() for line in self.cleaned_data["traveller_names"].splitlines() if line.strip()]
        if names and len(names) != self.count:
            raise forms.ValidationError(f"Enter one name per traveller ({self.count} total), or leave the list blank.")
        return names


def _visible_leads(user):
    return leads_for(user).filter(pipeline__preset=Pipeline.Preset.TRAVEL)


def _source(kind, pk, leads):
    if kind == "hotel":
        return get_object_or_404(
            HotelReservation.objects.filter(booking__deal__lead__in=leads).select_related("booking__deal"), pk=pk
        )
    if kind == "service":
        return get_object_or_404(ManualTravelService.objects.filter(lead__in=leads), pk=pk)
    raise Http404


def _stamp(value):
    return timezone.localtime(value).strftime("%d %b %Y, %H:%M %Z")


def _supplier_lines(record, *, hotel, external, reference):
    supplier_name = record.hotel_name if hotel else record.provider
    supplier_type = TravelSupplier.Type.HOTEL if hotel else SUPPLIER_TYPES[record.kind]
    lines = [supplier_name]
    if record.supplier_id:
        supplier = (
            TravelSupplier.objects.filter(pk=record.supplier_id, supplier_type=supplier_type)
            .only("name", "service_email", "service_phone")
            .first()
        )
        if supplier:
            if supplier.name != supplier_name:
                lines.append(f"Directory vendor: {supplier.name}")
            if supplier.service_phone:
                lines.append(f"Service phone: {supplier.service_phone}")
            if supplier.service_email:
                lines.append(f"Service email: {supplier.service_email}")
    if external:
        lines.extend(["Supplier confirmation recorded manually.", f"Supplier reference: {reference}"])
    else:
        lines.append("Agency recorded - supplier confirmation unverified.")
        if reference:
            lines.append(f"Recorded reference: {reference}")
    lines.append("No live availability check was performed.")
    return lines


def _itinerary_lines(itinerary):
    if itinerary is None:
        return []
    lines = [f"{itinerary.title} / Version {itinerary.version}"]
    days = list(itinerary.days.all()[:101])
    if len(days) > 100:
        raise VoucherPDFError("Choose an itinerary with up to 100 days or use the reservation schedule.")
    for day in days:
        details = " / ".join(filter(None, [day.date.isoformat() if day.date else "", day.title, day.destination]))
        extras = [
            f"{label}: {value}"
            for label, value in (
                ("Activities", day.activities),
                ("Hotel", day.hotel),
                ("Meals", day.meals),
                ("Transfer", day.transfer),
            )
            if value
        ]
        lines.append("\n".join([f"Day {day.day_number} - {details}", *extras]))
    return lines


@sensitive_variables()
def _snapshot(lead, booking, record, form, *, hotel, external, reference):
    data = form.cleaned_data
    if hotel:
        schedule = [
            f"Check-in: {record.check_in:%d %b %Y} / Check-out: {record.check_out:%d %b %Y}",
            f"Location: {record.location}",
            f"Room: {record.room_category} / Rooms: {record.rooms}",
        ]
        if record.meals:
            schedule.append(f"Meal plan: {record.meals}")
        count = record.occupants
    else:
        schedule = [f"Starts: {_stamp(record.starts_at)}"]
        if record.ends_at:
            schedule.append(f"Ends: {_stamp(record.ends_at)}")
        if record.origin and record.destination:
            schedule.append(f"Route: {record.origin} to {record.destination}")
        if record.transport_type:
            schedule.append(f"Transfer: {record.get_transport_type_display()}")
        if record.activity:
            schedule.append(f"Activity: {record.activity}")
        count = record.passengers
    traveller_lines = [f"Booking contact: {lead.customer.name}", f"Traveller count for this reservation: {count}"]
    if data["traveller_names"]:
        traveller_lines += ["Traveller names:", *data["traveller_names"]]
    booking_lines = [
        f"Agency: {lead.branch.business.name}",
        f"CRM enquiry: #{lead.pk}",
        f"Reservation: {record.pk} / {'Hotel' if hotel else record.get_kind_display()}",
    ]
    if booking:
        booking_lines.extend(
            [
                f"Booking reference: {booking.reference}",
                f"Destination: {booking.destination}",
                f"Trip dates: {booking.trip_start:%d %b %Y} to {booking.trip_end:%d %b %Y}",
            ]
        )
    itinerary = _itinerary_lines(data["itinerary"])
    sections = [
        ["Booking and reservation", booking_lines],
        ["Travellers", traveller_lines],
        ["Supplier and confirmation", _supplier_lines(record, hotel=hotel, external=external, reference=reference)],
        ["Reservation itinerary", schedule],
    ]
    if itinerary:
        sections.append(["Trip itinerary", itinerary])
    sections.append(["Cancellation terms", [data["cancellation_terms"]]])
    return {
        "sections": sections,
        "itinerary_id": data["itinerary"].pk if data["itinerary"] else None,
        "traveller_names": data["traveller_names"],
        "cancellation_terms": data["cancellation_terms"],
    }


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("traveller_names", "cancellation_terms")
@sensitive_variables()
@transaction.atomic
def reservation(request, kind, pk):
    visible = _visible_leads(request.user)
    record = _source(kind, pk, visible)
    hotel = kind == "hotel"
    posting = request.method == "POST"
    lead_id = record.booking.deal.lead_id if hotel else record.lead_id
    lead_query = visible.select_related("customer")
    booking_query = TravelBooking.objects.filter(deal__lead_id=lead_id)
    if posting:
        lead_query = lead_query.select_for_update(of=("self",))
        booking_query = booking_query.select_for_update()
    lead = get_object_or_404(lead_query, pk=lead_id)
    booking = booking_query.first()
    if hotel and booking is None:
        raise Http404
    if posting:
        # Match the lead → booking order used when changing the booking itself.
        source_query = type(record).objects.select_for_update()
        scope = {"booking_id": booking.pk} if hotel else {"lead": lead}
        record = get_object_or_404(source_query, pk=pk, **scope)
    versions = record.voucher_versions.defer("pdf", "snapshot")
    latest = versions.first()
    version = latest.version if latest else 0
    deal = getattr(lead, "deal", None)
    eligible = (
        record.status == "confirmed"
        and lead.status != lead.Status.LOST
        and (deal is None or deal.is_active)
        and (booking is None or booking.status == TravelBooking.Status.CONFIRMED)
    )
    reference = (record.reference_number if hotel else record.reference).strip()
    external = record.confirmation_basis == ("supplier_confirmed" if hotel else "vendor")
    eligible = eligible and (bool(reference) or not external)
    initial = {"previous_version": version, "source_version": record.updated_at.isoformat()}
    previous = latest.snapshot if latest else None
    if previous is not None:
        initial.update(
            itinerary=previous["itinerary_id"],
            traveller_names="\n".join(previous["traveller_names"]),
            cancellation_terms=previous["cancellation_terms"],
        )
    form = VoucherForm(
        request.POST if posting else None,
        initial=initial,
        lead=lead,
        count=record.occupants if hotel else record.passengers,
    )
    status = 200
    conflict = ""
    if posting:
        if not eligible:
            status, conflict = 409, "Only active confirmed reservations can be issued as vouchers."
        elif form.is_valid():
            data = form.cleaned_data
            if data["previous_version"] != version or data["source_version"] != initial["source_version"]:
                status, conflict = 409, "The reservation or voucher history changed. Reload before issuing."
            else:
                try:
                    snapshot = _snapshot(
                        lead, booking, record, form, hotel=hotel, external=external, reference=reference
                    )
                    if previous != snapshot:
                        issued = timezone.now()
                        number = latest.number if latest else f"TV-{'H' if hotel else 'S'}-{pk:06d}"
                        pdf = render_voucher(number, version + 1, _stamp(issued), snapshot)
                        voucher = record.voucher_versions.create(
                            number=number,
                            version=version + 1,
                            snapshot=snapshot,
                            pdf=pdf,
                            issued_at=issued,
                            issued_by=request.user,
                        )
                        record_event(request, "travel.voucher_issued", target=voucher, branch=lead.branch)
                except VoucherPDFError as exc:
                    form.add_error(None, str(exc))
                else:
                    return redirect("travel:voucher_reservation", kind=kind, pk=pk)
    return render(
        request,
        "travel/voucher_reservation.html",
        {
            "lead": lead,
            "record": record,
            "booking": booking,
            "versions": versions,
            "latest": latest,
            "form": form,
            "eligible": eligible,
            "conflict": conflict,
            "external": external,
            "reference": reference,
        },
        status=status,
    )


@never_cache
@login_required
@require_GET
def download(request, pk):
    visible = _visible_leads(request.user)
    cancelled = (
        Q(hotel__status="cancelled")
        | Q(service__status="cancelled")
        | Q(hotel__booking__status="cancelled")
        | Q(service__lead__deal__booking__status="cancelled")
        | Q(hotel__booking__deal__status="cancelled")
        | Q(service__lead__deal__status="cancelled")
        | Q(service__lead__travel_cancellation__isnull=False)
    )
    historical = (
        Q(hotel__status="completed")
        | Q(service__status="completed")
        | Q(hotel__booking__status="completed")
        | Q(service__lead__deal__booking__status="completed")
        | Q(service__lead__status="lost")
    )
    voucher = get_object_or_404(
        VoucherVersion.objects.filter(Q(hotel__booking__deal__lead__in=visible) | Q(service__lead__in=visible))
        .only("number", "version", "pdf")
        .annotate(
            lifecycle=Case(
                When(cancelled, then=Value("cancelled")),
                When(historical, then=Value("historical")),
                default=Value("issued"),
            )
        ),
        pk=pk,
    )
    response = HttpResponse(bytes(voucher.pdf), content_type="application/pdf")
    suffix = f"-{voucher.lifecycle}" if voucher.lifecycle != "issued" else ""
    response["Content-Disposition"] = f'attachment; filename="{voucher.number}-v{voucher.version}{suffix}.pdf"'
    response["X-Voucher-Status"] = voucher.lifecycle
    response["X-Content-Type-Options"] = "nosniff"
    return response
