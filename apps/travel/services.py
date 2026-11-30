from __future__ import annotations

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.audit.services import record_event
from apps.leads.models import Activity, Stage
from apps.leads.services import LeadActionError, _lock_open_lead, _touch

from .models import ItineraryDay, ItineraryRevision, TravelEnquiry

QUOTE_STAGE_KEY = "quote_shared"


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
