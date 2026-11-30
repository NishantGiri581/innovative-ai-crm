from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.audit.services import record_event
from apps.leads.models import Activity, Stage
from apps.leads.services import LeadActionError, _lock_open_lead, _touch

from .models import ItineraryDay, ItineraryRevision, Quotation, SupplierCostLine, TravelEnquiry

QUOTE_STAGE_KEY = "quote_shared"
MAX_QUOTATION_AMOUNT = Decimal("9999999999.99")


def record_quote(request, scoped_qs, lead_id: int, *, amount, currency, shared_on) -> TravelEnquiry:
    """Save the quote on a travel enquiry and move the lead to "Quote Shared" if it is earlier in the pipeline."""
    with transaction.atomic():
        lead = _lock_open_lead(scoped_qs, lead_id)
        if not lead.pipeline.is_travel:
            raise LeadActionError("Quotes are recorded on Tour & Travel enquiries only.")
        travel = TravelEnquiry.objects.select_for_update().filter(lead=lead).first()
        if travel is None:
            raise LeadActionError("Add the travel details first.")
        previous = (travel.quoted_amount, travel.quote_currency, travel.quote_shared_on)
        travel.quoted_amount = amount
        travel.quote_currency = currency
        travel.quote_shared_on = shared_on
        travel.save(update_fields=["quoted_amount", "quote_currency", "quote_shared_on", "updated_at"])

        moved_to = None
        quote_stage = Stage.objects.filter(
            pipeline=lead.pipeline, key=QUOTE_STAGE_KEY, kind=Stage.Kind.OPEN, is_active=True
        ).first()
        if quote_stage and lead.stage.position < quote_stage.position:
            lead.stage = quote_stage
            moved_to = quote_stage.name
        _touch(lead)
        lead.save(update_fields=["stage", "last_activity_at", "updated_at"])

        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.QUOTE,
            actor=request.user,
            data={"amount": str(amount), "currency": currency, "shared_on": str(shared_on), "stage": moved_to},
        )
        record_event(
            request,
            "travel.quote_recorded",
            target=lead,
            branch=lead.branch,
            changes={
                "quoted_amount": [str(previous[0]) if previous[0] is not None else None, str(amount)],
                "quote_currency": [previous[1] if previous[0] is not None else None, currency],
                "quote_shared_on": [str(previous[2]) if previous[2] else None, str(shared_on)],
            },
        )
    return travel


def create_itinerary_revision(request, scoped_qs, lead_id: int, *, title: str, notes: str = "") -> ItineraryRevision:
    with transaction.atomic():
        lead = scoped_qs.select_for_update().filter(pk=lead_id).first()
        if lead is None:
            raise LeadActionError("This enquiry is not available to you.")
        if not lead.pipeline.is_travel:
            raise LeadActionError("Itineraries are available only for Tour & Travel enquiries.")
        latest = (
            ItineraryRevision.objects.select_for_update()
            .filter(lead=lead)
            .aggregate(version=Max("version"))
            .get("version")
            or 0
        )
        previous = ItineraryRevision.objects.filter(lead=lead).order_by("-version").first()
        if title == "Itinerary v0" or title.startswith("Itinerary v"):
            title = f"Itinerary v{latest + 1}"
        revision = ItineraryRevision.objects.create(
            lead=lead,
            version=latest + 1,
            title=title,
            notes=notes,
            status=ItineraryRevision.Status.DRAFT,
            created_by=request.user,
        )
        if previous is not None:
            ItineraryDay.objects.bulk_create(
                [
                    ItineraryDay(
                        revision=revision,
                        day_number=day.day_number,
                        date=day.date,
                        title=day.title,
                        destination=day.destination,
                        activities=day.activities,
                        hotel=day.hotel,
                        meals=day.meals,
                        transfer=day.transfer,
                        notes=day.notes,
                        position=day.position,
                    )
                    for day in previous.days.all()
                ]
            )
        record_event(
            request,
            "travel.itinerary_created",
            target=revision,
            branch=lead.branch,
            changes={"lead": [None, lead.pk], "version": [None, revision.version]},
        )
    return revision


def share_itinerary(request, revision_id: int, scoped_qs) -> ItineraryRevision:
    with transaction.atomic():
        revision = (
            ItineraryRevision.objects.select_for_update()
            .select_related("lead")
            .filter(pk=revision_id, lead__in=scoped_qs)
            .first()
        )
        if revision is None:
            raise LeadActionError("This itinerary is not available to you.")
        if revision.status == ItineraryRevision.Status.FINAL:
            raise LeadActionError("A final itinerary is already locked.")
        if revision.status == ItineraryRevision.Status.SHARED:
            return revision
        revision.status = ItineraryRevision.Status.SHARED
        revision.shared_at = timezone.now()
        revision.save(update_fields=["status", "shared_at", "updated_at"])
        record_event(
            request,
            "travel.itinerary_shared",
            target=revision,
            branch=revision.lead.branch,
            changes={"status": ["draft", "shared"]},
        )
    return revision


def finalize_itinerary(request, revision_id: int, scoped_qs) -> ItineraryRevision:
    with transaction.atomic():
        revision = (
            ItineraryRevision.objects.select_for_update()
            .select_related("lead")
            .filter(pk=revision_id, lead__in=scoped_qs)
            .first()
        )
        if revision is None:
            raise LeadActionError("This itinerary is not available to you.")
        if revision.status != ItineraryRevision.Status.SHARED:
            raise LeadActionError("Only a shared itinerary can be finalized.")
        revision.status = ItineraryRevision.Status.FINAL
        revision.finalized_at = timezone.now()
        revision.save(update_fields=["status", "finalized_at", "updated_at"])
        record_event(
            request,
            "travel.itinerary_finalized",
            target=revision,
            branch=revision.lead.branch,
            changes={"status": ["shared", "final"]},
        )
    return revision


def save_itinerary_day(request, revision_id: int, scoped_qs, cleaned: dict) -> ItineraryDay:
    with transaction.atomic():
        revision = (
            ItineraryRevision.objects.select_for_update()
            .select_related("lead")
            .filter(pk=revision_id, lead__in=scoped_qs)
            .first()
        )
        if revision is None:
            raise LeadActionError("This itinerary is not available to you.")
        if revision.status != ItineraryRevision.Status.DRAFT:
            raise LeadActionError("Shared or final itineraries cannot be edited.")
        travel = getattr(revision.lead, "travel", None)
        day_number = cleaned["day_number"]
        day_date = cleaned.get("date")
        if travel is not None:
            if travel.travel_start and day_date and day_date < travel.travel_start:
                raise LeadActionError("The itinerary day cannot be before the trip start.")
            if travel.travel_end and day_date and day_date > travel.travel_end:
                raise LeadActionError("The itinerary day cannot be after the trip end.")
        day, _created = ItineraryDay.objects.select_for_update().get_or_create(
            revision=revision,
            day_number=day_number,
            defaults={
                "date": day_date,
                "title": cleaned["title"],
                "destination": cleaned.get("destination", ""),
                "activities": cleaned.get("activities", ""),
                "hotel": cleaned.get("hotel", ""),
                "meals": cleaned.get("meals", ""),
                "transfer": cleaned.get("transfer", ""),
                "notes": cleaned.get("notes", ""),
                "position": day_number,
            },
        )
        if not _created:
            day.date = day_date
            day.title = cleaned["title"]
            day.destination = cleaned.get("destination", "")
            day.activities = cleaned.get("activities", "")
            day.hotel = cleaned.get("hotel", "")
            day.meals = cleaned.get("meals", "")
            day.transfer = cleaned.get("transfer", "")
            day.notes = cleaned.get("notes", "")
            day.position = day_number
            day.save()
        record_event(
            request,
            "travel.itinerary_day_saved",
            target=revision,
            branch=revision.lead.branch,
            changes={"day": [None, day_number], "title": [None, day.title]},
        )
    return day


def create_quotation(request, scoped_qs, lead_id: int, cleaned: dict) -> Quotation:
    with transaction.atomic():
        lead = scoped_qs.select_for_update().filter(pk=lead_id).first()
        if lead is None:
            raise LeadActionError("This enquiry is not available to you.")
        if not lead.pipeline.is_travel:
            raise LeadActionError("Quotations are available only for Tour & Travel enquiries.")
        travel = TravelEnquiry.objects.select_for_update().filter(lead=lead).first()
        if travel is None:
            raise LeadActionError("Add the travel details before creating a quotation.")
        latest = (
            Quotation.objects.select_for_update().filter(lead=lead).aggregate(version=Max("version")).get("version")
            or 0
        )
        quotation = Quotation.objects.create(
            lead=lead,
            version=latest + 1,
            currency=cleaned["currency"],
            valid_until=cleaned["valid_until"],
            subtotal=cleaned["subtotal"],
            discount=cleaned["discount"],
            tax=cleaned["tax"],
            grand_total=cleaned["grand_total"],
            inclusions=cleaned["inclusions"],
            exclusions=cleaned["exclusions"],
            terms=cleaned["terms"],
            created_by=request.user,
        )
        record_event(
            request,
            "travel.quotation_created",
            target=quotation,
            branch=lead.branch,
            changes={
                "version": [None, quotation.version],
                "grand_total": [None, str(quotation.grand_total)],
            },
        )
    return quotation


def update_draft_quotation(request, quotation_id: int, scoped_qs, cleaned: dict) -> Quotation:
    with transaction.atomic():
        quotation = (
            Quotation.objects.select_for_update()
            .select_related("lead")
            .filter(pk=quotation_id, lead__in=scoped_qs)
            .first()
        )
        if quotation is None:
            raise LeadActionError("This quotation is not available to you.")
        if quotation.status != Quotation.Status.DRAFT:
            raise LeadActionError("Only draft quotations can be edited.")
        has_cost_lines = quotation.cost_lines.exists()
        if has_cost_lines and cleaned["currency"] != quotation.currency:
            raise LeadActionError("A costed quotation must keep its currency; FX conversion is not automatic.")
        fields = (
            "currency",
            "valid_until",
            "discount",
            "tax",
            "grand_total",
            "inclusions",
            "exclusions",
            "terms",
        )
        if not has_cost_lines:
            fields = ("subtotal", *fields)
        else:
            cleaned["subtotal"] = quotation.subtotal
        changed_fields = []
        for field in fields:
            previous = getattr(quotation, field)
            current = cleaned[field]
            if previous != current:
                changed_fields.append(field)
            setattr(quotation, field, current)
        quotation.save(update_fields=[*fields, "updated_at"])
        record_event(
            request,
            "travel.quotation_updated",
            target=quotation,
            branch=quotation.lead.branch,
            changes={"fields": [None, changed_fields]},
        )
    return quotation


def add_supplier_cost(request, quotation_id: int, scoped_qs, cleaned: dict) -> SupplierCostLine:
    with transaction.atomic():
        quotation = Quotation.objects.select_for_update().filter(pk=quotation_id, lead__in=scoped_qs).first()
        if quotation is None:
            raise LeadActionError("This quotation is not available to you.")
        if quotation.status != Quotation.Status.DRAFT:
            raise LeadActionError("Supplier costs can only be added to a draft quotation.")
        supplier = cleaned["supplier"]
        if not supplier.is_active:
            raise LeadActionError("Choose an active supplier.")
        line = SupplierCostLine.objects.create(
            quotation=quotation,
            supplier=supplier,
            category=cleaned["category"],
            description=cleaned["description"],
            quantity=cleaned["quantity"],
            unit_cost=cleaned["unit_cost"],
            created_by=request.user,
        )
        record_event(
            request,
            "travel.supplier_cost_added",
            target=quotation,
            branch=quotation.lead.branch,
            changes={
                "supplier": [None, supplier.name],
                "category": [None, line.category],
                "line_total": [None, str(line.extended_cost)],
            },
        )
    return line


def remove_supplier_cost(request, cost_line_id: int, scoped_qs) -> int:
    with transaction.atomic():
        line = (
            SupplierCostLine.objects.select_for_update()
            .select_related("quotation", "quotation__lead")
            .filter(pk=cost_line_id, quotation__lead__in=scoped_qs)
            .first()
        )
        if line is None:
            raise LeadActionError("This supplier cost is not available to you.")
        quotation = Quotation.objects.select_for_update().get(pk=line.quotation_id)
        if quotation.status != Quotation.Status.DRAFT:
            raise LeadActionError("Supplier costs can only be removed from a draft quotation.")
        reference = f"{line.supplier.name}: {line.description}"
        line.delete()
        record_event(
            request,
            "travel.supplier_cost_removed",
            target=quotation,
            branch=quotation.lead.branch,
            changes={"supplier_cost": [reference, None]},
        )
        return quotation.pk


def _supplier_cost_snapshot(quotation, markup_percent: Decimal) -> dict:
    cost_lines = list(quotation.cost_lines.all())
    if not cost_lines:
        raise LeadActionError("Add at least one supplier cost before applying markup.")
    supplier_cost_total = sum((line.extended_cost for line in cost_lines), Decimal("0.00")).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    markup_amount = (supplier_cost_total * markup_percent / Decimal("100")).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    subtotal = supplier_cost_total + markup_amount
    if subtotal > MAX_QUOTATION_AMOUNT:
        raise LeadActionError("Supplier costs and markup exceed the supported quotation amount.")
    if quotation.discount > subtotal:
        raise LeadActionError("Discount cannot exceed the supplier-cost subtotal.")
    grand_total = subtotal - quotation.discount + quotation.tax
    if grand_total > MAX_QUOTATION_AMOUNT:
        raise LeadActionError("Supplier costs, markup and tax exceed the supported quotation amount.")
    return {
        "supplier_cost_total": supplier_cost_total,
        "markup_percent": markup_percent,
        "markup_amount": markup_amount,
        "subtotal": subtotal,
        "grand_total": grand_total,
        "costing_applied": True,
    }


def apply_supplier_costing(request, quotation_id: int, scoped_qs, *, markup_percent: Decimal) -> Quotation:
    with transaction.atomic():
        quotation = (
            Quotation.objects.select_for_update()
            .select_related("lead")
            .filter(pk=quotation_id, lead__in=scoped_qs)
            .first()
        )
        if quotation is None:
            raise LeadActionError("This quotation is not available to you.")
        if quotation.status != Quotation.Status.DRAFT:
            raise LeadActionError("Supplier costing can only be applied to a draft quotation.")
        previous = {
            "supplier_cost_total": str(quotation.supplier_cost_total),
            "markup_percent": str(quotation.markup_percent),
            "markup_amount": str(quotation.markup_amount),
            "subtotal": str(quotation.subtotal),
            "grand_total": str(quotation.grand_total),
        }
        snapshot = _supplier_cost_snapshot(quotation, markup_percent)
        for field, value in snapshot.items():
            setattr(quotation, field, value)
        quotation.save(
            update_fields=[
                "supplier_cost_total",
                "markup_percent",
                "markup_amount",
                "subtotal",
                "grand_total",
                "costing_applied",
                "updated_at",
            ]
        )
        record_event(
            request,
            "travel.quotation_costing_applied",
            target=quotation,
            branch=quotation.lead.branch,
            changes={
                "costing": [
                    previous,
                    {
                        "supplier_cost_total": str(snapshot["supplier_cost_total"]),
                        "markup_percent": str(snapshot["markup_percent"]),
                        "markup_amount": str(snapshot["markup_amount"]),
                        "subtotal": str(snapshot["subtotal"]),
                        "grand_total": str(quotation.grand_total),
                    },
                ]
            },
        )
    return quotation


def copy_quotation(
    request,
    scoped_qs,
    lead_id: int,
    *,
    currency: str,
    valid_until,
) -> Quotation:
    with transaction.atomic():
        lead = scoped_qs.select_for_update().filter(pk=lead_id).first()
        if lead is None:
            raise LeadActionError("This enquiry is not available to you.")
        previous = Quotation.objects.select_for_update().filter(lead=lead).order_by("-version").first()
        if previous is None:
            raise LeadActionError("Create a quotation before adding a revision.")
        previous_cost_lines = list(previous.cost_lines.all())
        if previous_cost_lines and currency != previous.currency:
            raise LeadActionError("A costed quotation must keep its currency; FX conversion is not automatic.")
        latest = previous.version
        quotation = Quotation.objects.create(
            lead=lead,
            version=latest + 1,
            currency=currency,
            valid_until=valid_until,
            subtotal=previous.subtotal,
            discount=previous.discount,
            tax=previous.tax,
            grand_total=previous.grand_total,
            inclusions=previous.inclusions,
            exclusions=previous.exclusions,
            terms=previous.terms,
            supplier_cost_total=previous.supplier_cost_total,
            markup_percent=previous.markup_percent,
            markup_amount=previous.markup_amount,
            costing_applied=False,
            status=Quotation.Status.DRAFT,
            created_by=request.user,
        )
        if previous_cost_lines:
            SupplierCostLine.objects.bulk_create(
                [
                    SupplierCostLine(
                        quotation=quotation,
                        supplier=line.supplier,
                        category=line.category,
                        description=line.description,
                        quantity=line.quantity,
                        unit_cost=line.unit_cost,
                        created_by=request.user,
                    )
                    for line in previous_cost_lines
                ]
            )
            if previous.costing_applied:
                quotation.refresh_from_db()
                snapshot = _supplier_cost_snapshot(quotation, previous.markup_percent)
                for field, value in snapshot.items():
                    setattr(quotation, field, value)
                quotation.save(
                    update_fields=[
                        "supplier_cost_total",
                        "markup_percent",
                        "markup_amount",
                        "subtotal",
                        "grand_total",
                        "costing_applied",
                        "updated_at",
                    ]
                )
        record_event(
            request,
            "travel.quotation_created",
            target=quotation,
            branch=lead.branch,
            changes={"version": [None, quotation.version], "copied_from": [None, previous.pk]},
        )
    return quotation


def scoped_quotation(quotation_id: int, scoped_qs):
    return Quotation.objects.select_related("lead", "lead__branch").filter(pk=quotation_id, lead__in=scoped_qs).first()


def share_quotation(request, quotation_id: int, scoped_qs) -> Quotation:
    with transaction.atomic():
        quotation = (
            Quotation.objects.select_for_update()
            .select_related("lead")
            .filter(pk=quotation_id, lead__in=scoped_qs)
            .first()
        )
        if quotation is None:
            raise LeadActionError("This quotation is not available to you.")
        if quotation.status == Quotation.Status.ACCEPTED:
            raise LeadActionError("Accepted quotations cannot be changed.")
        if quotation.status != Quotation.Status.DRAFT:
            raise LeadActionError("Only a draft quotation can be shared.")
        if quotation.valid_until < timezone.localdate():
            raise LeadActionError("This quotation is already expired.")
        if quotation.cost_lines.exists() and not quotation.costing_applied:
            raise LeadActionError("Apply supplier costing before sharing this quotation.")
        quotation.status = Quotation.Status.SHARED
        quotation.save(update_fields=["status", "updated_at"])
        travel = getattr(quotation.lead, "travel", None)
        if travel is not None:
            travel.quoted_amount = quotation.grand_total
            travel.quote_currency = quotation.currency
            travel.quote_shared_on = timezone.localdate()
            travel.save(update_fields=["quoted_amount", "quote_currency", "quote_shared_on", "updated_at"])
        record_event(
            request,
            "travel.quotation_shared",
            target=quotation,
            branch=quotation.lead.branch,
            changes={"status": ["draft", "shared"]},
        )
    return quotation


def accept_quotation(request, quotation_id: int, scoped_qs, *, approval_name: str) -> Quotation:
    with transaction.atomic():
        quotation = (
            Quotation.objects.select_for_update()
            .select_related("lead")
            .filter(pk=quotation_id, lead__in=scoped_qs)
            .first()
        )
        if quotation is None:
            raise LeadActionError("This quotation is not available to you.")
        if quotation.status != Quotation.Status.SHARED:
            raise LeadActionError("Only a shared quotation can be accepted.")
        if quotation.valid_until < timezone.localdate():
            raise LeadActionError("This quotation has expired.")
        name = " ".join(approval_name.split())
        if not name:
            raise LeadActionError("Customer approval name is required.")
        quotation.status = Quotation.Status.ACCEPTED
        quotation.approved_by_name = name
        quotation.approved_at = timezone.now()
        quotation.save(update_fields=["status", "approved_by_name", "approved_at", "updated_at"])
        record_event(
            request,
            "travel.quotation_accepted",
            target=quotation,
            branch=quotation.lead.branch,
            changes={"approved_by": [None, name], "status": ["shared", "accepted"]},
        )
    return quotation


def reject_quotation(request, quotation_id: int, scoped_qs, *, reason: str) -> Quotation:
    with transaction.atomic():
        quotation = (
            Quotation.objects.select_for_update()
            .select_related("lead")
            .filter(pk=quotation_id, lead__in=scoped_qs)
            .first()
        )
        if quotation is None:
            raise LeadActionError("This quotation is not available to you.")
        if quotation.status != Quotation.Status.SHARED:
            raise LeadActionError("Only a shared quotation can be rejected.")
        if quotation.valid_until < timezone.localdate():
            raise LeadActionError("This quotation has expired.")
        reason = " ".join(reason.split())
        if not reason:
            raise LeadActionError("A rejection reason is required.")
        quotation.status = Quotation.Status.REJECTED
        quotation.rejection_reason = reason
        quotation.save(update_fields=["status", "rejection_reason", "updated_at"])
        record_event(
            request,
            "travel.quotation_rejected",
            target=quotation,
            branch=quotation.lead.branch,
            changes={"status": ["shared", "rejected"], "reason": [None, reason]},
        )
    return quotation


def expire_quotation(request, quotation_id: int, scoped_qs) -> Quotation:
    with transaction.atomic():
        quotation = (
            Quotation.objects.select_for_update()
            .select_related("lead")
            .filter(pk=quotation_id, lead__in=scoped_qs)
            .first()
        )
        if quotation is None:
            raise LeadActionError("This quotation is not available to you.")
        if quotation.status in {Quotation.Status.ACCEPTED, Quotation.Status.REJECTED}:
            raise LeadActionError("Terminal quotations cannot be expired.")
        if quotation.valid_until >= timezone.localdate():
            raise LeadActionError("This quotation has not reached its validity date.")
        old_status = quotation.status
        quotation.status = Quotation.Status.EXPIRED
        quotation.save(update_fields=["status", "updated_at"])
        record_event(
            request,
            "travel.quotation_expired",
            target=quotation,
            branch=quotation.lead.branch,
            changes={"status": [old_status, "expired"]},
        )
    return quotation
