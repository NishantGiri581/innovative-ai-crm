from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.audit.services import model_changes, record_event
from apps.leads.models import Pipeline
from apps.leads.selectors import leads_for

from .forms import reservation_suppliers
from .models import ItineraryDay, ManualTravelService, TravelBooking, TravelPackage, TravelSupplier

Service = ManualTravelService
Status = Service.Status
TERMINAL = {Status.CANCELLED, Status.COMPLETED}
TRANSITIONS = {
    Status.DRAFT: {Status.DRAFT, Status.REQUESTED, Status.CONFIRMED, Status.CANCELLED},
    Status.REQUESTED: {Status.REQUESTED, Status.CONFIRMED, Status.CANCELLED},
    Status.CONFIRMED: {Status.CONFIRMED, Status.CANCELLED, Status.COMPLETED},
}
KIND_FIELDS = {
    Service.Kind.FLIGHT: ("origin", "destination"),
    Service.Kind.TRANSPORT: ("transport_type", "origin", "destination", "driver"),
    Service.Kind.SIGHTSEEING: ("activity", "itinerary_day", "package"),
}
SUPPLIER_TYPES = {
    Service.Kind.FLIGHT: TravelSupplier.Type.AIRLINE,
    Service.Kind.TRANSPORT: TravelSupplier.Type.TRANSPORT,
    Service.Kind.SIGHTSEEING: TravelSupplier.Type.SIGHTSEEING,
}


class DateTimeInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self):
        super().__init__(format="%Y-%m-%dT%H:%M:%S", attrs={"step": 1})


class ManualTravelServiceForm(forms.ModelForm):
    version = forms.CharField(widget=forms.HiddenInput, required=False)
    passengers = forms.IntegerField(min_value=1, max_value=999, initial=1)

    class Meta:
        model = Service
        fields = (
            "provider",
            "supplier",
            "reference",
            "origin",
            "destination",
            "transport_type",
            "driver",
            "activity",
            "itinerary_day",
            "package",
            "starts_at",
            "ends_at",
            "passengers",
            "status",
            "confirmation_basis",
            "cancel_reason",
        )
        widgets = {"starts_at": DateTimeInput(), "ends_at": DateTimeInput()}
        help_texts = {
            "confirmation_basis": "Choose vendor confirmation only after receiving it outside the CRM.",
            "cancel_reason": "Required when cancelling a record.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        record = self.instance
        self.fields["supplier"].queryset = reservation_suppliers(SUPPLIER_TYPES[record.kind], record.supplier_id)
        relevant_fields = KIND_FIELDS[record.kind]
        for field in set().union(*KIND_FIELDS.values()) - set(relevant_fields):
            del self.fields[field]
        if record.kind == Service.Kind.SIGHTSEEING:
            self.fields["itinerary_day"].queryset = ItineraryDay.objects.filter(
                revision__lead_id=record.lead_id
            ).select_related("revision")
            self.fields["itinerary_day"].label_from_instance = lambda day: f"Version {day.revision.version} · {day}"
            self.fields["package"].queryset = TravelPackage.objects.filter(
                Q(is_active=True) | Q(pk=record.package_id)
            ).select_related("destination")
        if record.kind == Service.Kind.FLIGHT:
            self.fields["provider"].label = "Airline"
            self.fields["reference"].label = "PNR / reference"
        for field in relevant_fields:
            self.fields[field].required = field != "driver"
        self.fields["ends_at"].required = record.kind == Service.Kind.FLIGHT
        if record.pk:
            self.initial["version"] = record.updated_at.isoformat()
            allowed = TRANSITIONS[record.status]
        else:
            del self.fields["version"]
            allowed = {Status.DRAFT, Status.REQUESTED, Status.CONFIRMED}
        self.fields["status"].choices = [(value, label) for value, label in Status.choices if value in allowed]

    def clean(self):
        data = super().clean()
        start, end = data.get("starts_at"), data.get("ends_at")
        if start and end and end <= start:
            self.add_error("ends_at", "End time must be after start time.")
        day = data.get("itinerary_day")
        scheduling = not self.instance.pk or {"itinerary_day", "starts_at"}.intersection(self.changed_data)
        if scheduling and day and day.date and start and timezone.localtime(start).date() != day.date:
            self.add_error("starts_at", "Start time must fall on the selected itinerary day.")
        status = data.get("status")
        if data.get("confirmation_basis") == Service.Basis.VENDOR:
            if status not in {Status.CONFIRMED, *TERMINAL}:
                self.add_error("confirmation_basis", "Vendor confirmation requires a confirmed service.")
            if not data.get("reference"):
                self.add_error("reference", "Enter the reference actually supplied by the vendor.")
        if status == Status.COMPLETED and (end or start) and (end or start) > timezone.now():
            self.add_error("status", "The service must have taken place before completion.")
        reason = data.get("cancel_reason")
        if status == Status.CANCELLED and not reason:
            self.add_error("cancel_reason", "Enter a cancellation reason.")
        elif status and status != Status.CANCELLED and reason:
            self.add_error("cancel_reason", "Use a cancellation reason only when cancelling.")
        if self.instance.pk and (status == Status.CANCELLED or self.instance.status == Status.CONFIRMED):
            allowed = {"version", "status", "cancel_reason"}
            if status == Status.CONFIRMED:
                allowed.update({"confirmation_basis", "reference", "supplier"})
            if set(self.changed_data) - allowed:
                self.add_error(None, "Keep the recorded details when cancelling or completing a service.")
        return data


def _render_form(request, lead, record, form=None, *, status=200, conflict=None):
    return render(
        request,
        "travel/manual_service_form.html",
        {
            "lead": lead,
            "record": record,
            "form": form,
            "conflict": conflict,
            "time_zone": timezone.get_current_timezone_name(),
        },
        status=status,
    )


def _service_form(request, lead_id, *, kind=None, pk=None):
    scoped = leads_for(request.user).filter(pipeline__preset=Pipeline.Preset.TRAVEL)
    scoped = scoped.select_for_update(of=("self",)) if request.method == "POST" else scoped
    lead = get_object_or_404(scoped, pk=lead_id)
    deal = getattr(lead, "deal", None)
    booking = getattr(deal, "booking", None)
    if (
        lead.status == lead.Status.LOST
        or (deal and not deal.is_active)
        or (booking and booking.status != TravelBooking.Status.CONFIRMED)
    ):
        raise Http404
    if pk is None:
        record = Service(lead=lead, kind=kind)
    else:
        record = get_object_or_404(Service, pk=pk, lead=lead)
        if record.status in TERMINAL:
            return _render_form(request, lead, record, status=409, conflict="This service is read-only history.")
        if request.method == "POST" and request.POST.get("version") != record.updated_at.isoformat():
            return _render_form(
                request, lead, record, status=409, conflict="This service changed. Reopen it before editing."
            )
    editing = record.pk is not None
    before = {field: getattr(record, field) for field in ManualTravelServiceForm.Meta.fields} if editing else {}
    form = ManualTravelServiceForm(request.POST if request.method == "POST" else None, instance=record)
    if request.method == "POST" and form.is_valid():
        if not editing:
            record.created_by = request.user
        changes = model_changes(before, record, form.Meta.fields)
        if changes:
            form.save()
            if "reference" in changes:
                changes["reference"] = "changed"
            action = "travel.manual_service_updated" if editing else "travel.manual_service_created"
            record_event(request, action, target=record, branch=lead.branch, changes=changes)
        messages.success(request, "Travel service recorded.")
        return redirect("leads:detail", pk=lead.pk)
    return _render_form(request, lead, record, form)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def add_service(request, pk, kind):
    if kind not in Service.Kind.values:
        raise Http404
    return _service_form(request, pk, kind=kind)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def edit_service(request, pk):
    visible_leads = leads_for(request.user)
    record = get_object_or_404(Service.objects.only("lead_id").filter(lead__in=visible_leads), pk=pk)
    return _service_form(request, record.lead_id, pk=pk)
