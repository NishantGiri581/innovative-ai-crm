"""Lead and pipeline write operations. Each runs in one transaction with its timeline/audit rows."""

from __future__ import annotations

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.audit.services import model_changes, record_event

from . import presets
from .models import Activity, Lead, Pipeline, Stage


class LeadActionError(Exception):
    pass


def _share_lock(table: str, pk: int, where: str = "") -> bool:
    """``SELECT ... FOR SHARE`` on one row; True if it exists and matches ``where``.

    Shared locks do not block each other (many enquiries can be created or moved at once),
    but they conflict with the exclusive lock taken when an owner switches a stage off or a
    manager merges a customer — so those changes cannot interleave with a move or create.
    Must run inside a transaction. ``table``/``where`` are fixed strings from this module.
    """
    sql = f"SELECT 1 FROM {table} WHERE id = %s {where} FOR SHARE"  # noqa: S608 - constant identifiers only
    with connection.cursor() as cur:
        cur.execute(sql, [pk])
        return cur.fetchone() is not None


# ---------------------------------------------------------------- pipelines


def enable_preset(preset: str, *, make_default: bool = False) -> Pipeline:
    """Create (or re-activate) the pipeline for an industry preset. Idempotent."""
    data = presets.PRESETS[preset]
    with transaction.atomic():
        pipeline = Pipeline.objects.select_for_update().filter(preset=preset).first()
        if pipeline is None:
            try:
                with transaction.atomic():
                    pipeline = Pipeline.objects.create(name=data["name"], preset=preset)
                    Stage.objects.bulk_create(
                        Stage(pipeline=pipeline, key=key, name=name, kind=kind, position=(i + 1) * 10)
                        for i, (key, name, kind) in enumerate(data["stages"])
                    )
            except IntegrityError:  # enabled concurrently by another request
                pipeline = Pipeline.objects.select_for_update().get(preset=preset)
        if not pipeline.is_active:
            pipeline.is_active = True
            pipeline.save(update_fields=["is_active"])
        if make_default or not Pipeline.objects.filter(is_default=True).exists():
            set_default_pipeline(pipeline)
    return pipeline


def set_default_pipeline(pipeline: Pipeline) -> None:
    with transaction.atomic():
        list(Pipeline.objects.select_for_update().order_by("pk"))  # serialise default/on-off changes
        pipeline.refresh_from_db()
        Pipeline.objects.filter(is_default=True).exclude(pk=pipeline.pk).update(is_default=False)
        if not pipeline.is_default:
            pipeline.is_default = True
            pipeline.is_active = True
            pipeline.save(update_fields=["is_default", "is_active"])


def add_stage(pipeline: Pipeline, name: str) -> Stage:
    """Add an open stage just before the first won/lost stage."""
    with transaction.atomic():
        Pipeline.objects.select_for_update().get(pk=pipeline.pk)  # serialise stage changes per pipeline
        stages = list(pipeline.stages.select_for_update().order_by("position", "id"))
        first_closed = next((s for s in stages if s.kind != Stage.Kind.OPEN), None)
        last_open = max((s.position for s in stages if s.kind == Stage.Kind.OPEN), default=0)
        position = last_open + 1
        if first_closed and position >= first_closed.position:
            # Make room: shift closed stages down.
            for s in stages:
                if s.kind != Stage.Kind.OPEN:
                    s.position += 10
                    s.save(update_fields=["position"])
        existing_keys = {s.key for s in stages}
        n = 1
        while f"custom_{n}" in existing_keys:
            n += 1
        return Stage.objects.create(
            pipeline=pipeline, key=f"custom_{n}", name=name, kind=Stage.Kind.OPEN, position=position
        )


# ---------------------------------------------------------------- leads


def first_open_stage(pipeline: Pipeline) -> Stage:
    """First active open stage, share-locked so it cannot be switched off mid-create."""
    for stage in pipeline.stages.filter(kind=Stage.Kind.OPEN, is_active=True).order_by("position", "id"):
        if _share_lock("leads_stage", stage.pk, "AND is_active"):
            return stage
    raise LeadActionError("This pipeline has no active open stage.")


def _touch(lead: Lead, now=None):
    lead.last_activity_at = now or timezone.now()


def find_by_token(user, token) -> Lead | None:
    if not token:
        return None
    return Lead.objects.filter(creation_token=token, created_by=user).first()


def create_lead(request, form, *, customer, pipeline, travel_form=None, followup=None) -> tuple[Lead, bool]:
    """Create an enquiry (+ travel details, + optional first follow-up given as a dict of
    ``due_at``/``channel``/``purpose``) in one transaction."""
    actor = request.user
    token = form.cleaned_data.get("creation_token")
    existing = find_by_token(actor, token)
    if existing:
        return existing, False
    try:
        with transaction.atomic():
            # Share-lock the customer: a concurrent merge (exclusive lock) waits or makes this fail.
            if not _share_lock("customers_customer", customer.pk, "AND merged_into_id IS NULL"):
                raise LeadActionError("This customer was just merged into another record. Open that record instead.")
            lead = form.save(commit=False)
            form.apply_owner_defaults(lead)
            lead.customer = customer
            lead.pipeline = pipeline
            lead.stage = first_open_stage(pipeline)
            lead.status = Lead.Status.OPEN
            lead.created_by = actor
            lead.creation_token = token
            _touch(lead)
            lead.save()
            if travel_form is not None:
                travel = travel_form.save(commit=False)
                travel.lead = lead
                travel.save()
            Activity.objects.create(
                lead=lead,
                kind=Activity.Kind.CREATED,
                actor=actor,
                body=lead.requirement,
                data={"source": lead.get_source_display(), "stage": lead.stage.name},
            )
            if followup and followup.get("due_at"):
                from apps.followups.services import schedule_in_transaction

                schedule_in_transaction(request, lead, **followup)
            record_event(
                request,
                "lead.created",
                target=lead,
                branch=lead.branch,
                changes={"assigned_to": [None, str(lead.assigned_to)], "pipeline": [None, pipeline.name]},
            )
    except IntegrityError:
        existing = find_by_token(actor, token)
        if existing:
            return existing, False
        raise
    return lead, True


LEAD_FIELDS = ["source", "requirement", "expected_value"]
TRAVEL_FIELDS = [
    "destination",
    "package",
    "departure_city",
    "travel_start",
    "travel_end",
    "travellers",
    "budget",
    "package_requirements",
    "itinerary_notes",
]


def update_lead(request, scoped_qs, form, travel_form=None) -> Lead:
    """Apply LeadEditForm (+ TravelEnquiryForm) under a row lock; refuse stale forms; write only form fields."""
    from apps.travel.models import TravelEnquiry

    with transaction.atomic():
        lead = scoped_qs.select_for_update().filter(pk=form.instance.pk).first()
        if lead is None:
            raise LeadActionError("This enquiry is no longer available to you. Nothing was saved.")
        from apps.accounts.assignment import can_reassign

        if not lead.is_open and not can_reassign(request.user):
            raise LeadActionError("Closed enquiries can only be edited by an owner or manager.")
        if lead.status == Lead.Status.WON and travel_form is not None:
            raise LeadActionError("Trip details of a booked enquiry are kept on the booking.")
        if form.cleaned_data.get("version") != lead.updated_at.isoformat():
            raise LeadActionError(
                "Someone else changed this enquiry while you were editing, so your changes were not saved. "
                "Check the latest details and edit again."
            )
        fields = [f for f in LEAD_FIELDS if f in form.fields]
        before = {f: getattr(lead, f) for f in fields}
        for f in fields:
            setattr(lead, f, form.cleaned_data[f])
        changes = model_changes(before, lead, fields)
        if travel_form is not None:
            travel = TravelEnquiry.objects.select_for_update().filter(pk=lead.pk).first()
            travel_before = {f: getattr(travel, f) if travel else None for f in TRAVEL_FIELDS}
            if travel is None:
                travel = TravelEnquiry(lead=lead)
            new_start = travel_form.cleaned_data.get("travel_start")
            new_end = travel_form.cleaned_data.get("travel_end")
            effective_start = new_start if new_start is not None else travel.travel_start
            effective_end = new_end if new_end is not None else travel.travel_end
            from apps.travel.models import ItineraryDay

            invalid_day = False
            if effective_start is not None or effective_end is not None:
                for day in ItineraryDay.objects.filter(revision__lead=lead).exclude(date__isnull=True).only("date"):
                    if day.date is not None and (
                        (effective_start is not None and day.date < effective_start)
                        or (effective_end is not None and day.date > effective_end)
                    ):
                        invalid_day = True
                        break
            if invalid_day:
                raise LeadActionError(
                    "The trip dates cannot exclude existing itinerary days. Update or revise the itinerary first."
                )
            for f in TRAVEL_FIELDS:
                setattr(travel, f, travel_form.cleaned_data[f])
            travel.save()
            changes.update(model_changes(travel_before, travel, TRAVEL_FIELDS))
        for long_field in ("package_requirements", "itinerary_notes"):
            if long_field in changes:
                changes[long_field] = ["(changed)", "(changed)"]
        _touch(lead)
        lead.save(update_fields=[*fields, "last_activity_at", "updated_at"])
        if changes:
            Activity.objects.create(
                lead=lead, kind=Activity.Kind.EDITED, actor=request.user, data={"fields": sorted(changes)}
            )
            record_event(request, "lead.updated", target=lead, branch=lead.branch, changes=changes)
    return lead


def _lock_open_lead(scoped_qs, lead_id) -> Lead:
    lead = scoped_qs.select_for_update().filter(pk=lead_id).first()
    if lead is None:
        raise LeadActionError("This enquiry is not available to you.")
    if lead.status != Lead.Status.OPEN:
        raise LeadActionError("This enquiry is already closed.")
    return lead


def move_stage(request, scoped_qs, lead_id: int, stage_id: int) -> Lead:
    """Move an open lead to another open stage of its pipeline.

    Won/Lost are reached only through the close actions (phase 5), never by a stage move.
    """
    with transaction.atomic():
        lead = _lock_open_lead(scoped_qs, lead_id)
        stage = Stage.objects.filter(
            pk=stage_id, pipeline_id=lead.pipeline_id, kind=Stage.Kind.OPEN, is_active=True
        ).first()
        if stage is None or not _share_lock("leads_stage", stage.pk, "AND is_active"):
            raise LeadActionError("Choose an open stage from this enquiry's pipeline.")
        if stage.pk == lead.stage_id:
            return lead
        old = lead.stage
        lead.stage = stage
        _touch(lead)
        lead.save(update_fields=["stage", "last_activity_at", "updated_at"])
        Activity.objects.create(
            lead=lead, kind=Activity.Kind.STAGE, actor=request.user, data={"from": old.name, "to": stage.name}
        )
    return lead


def add_note(request, scoped_qs, lead_id: int, body: str) -> Activity:
    with transaction.atomic():
        lead = scoped_qs.select_for_update().filter(pk=lead_id).first()
        if lead is None:
            raise LeadActionError("This enquiry is not available to you.")
        _touch(lead)
        lead.save(update_fields=["last_activity_at", "updated_at"])
        return Activity.objects.create(lead=lead, kind=Activity.Kind.NOTE, actor=request.user, body=body)


def reassign_lead(request, scoped_qs, lead_id: int, *, branch, assigned_to) -> Lead:
    with transaction.atomic():
        lead = scoped_qs.select_for_update().filter(pk=lead_id).first()
        if lead is None:
            raise LeadActionError("This enquiry is not available to you.")
        before = {"branch": lead.branch, "assigned_to": lead.assigned_to}
        lead.branch = branch
        lead.assigned_to = assigned_to
        changes = model_changes(before, lead, ["branch", "assigned_to"])
        if not changes:
            return lead
        _touch(lead)
        lead.save(update_fields=["branch", "assigned_to", "last_activity_at", "updated_at"])
        from apps.followups.services import sync_pending_assignment
        from apps.integrations.communications import sync_lead_assignment

        sync_pending_assignment(lead)
        sync_lead_assignment(request, lead, before["branch"].pk)
        Activity.objects.create(
            lead=lead,
            kind=Activity.Kind.ASSIGNED,
            actor=getattr(request, "user", None),
            data={k: v[1] for k, v in changes.items()},
        )
        record_event(request, "lead.reassigned", target=lead, branch=lead.branch, changes=changes)
    return lead
