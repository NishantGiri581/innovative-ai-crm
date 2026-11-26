"""Create a preview batch, and confirm it exactly once (retry-safe)."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.services import record_event
from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.leads.models import Activity, Lead
from apps.leads.services import LeadActionError, first_open_stage
from apps.travel.models import TravelEnquiry

from . import parsing
from .models import ImportBatch

NS = uuid.UUID("6f4b8a52-6b7e-4d43-9a2e-0f3c1c1d2a10")


def create_batch(user, pipeline, upload) -> ImportBatch:
    data = upload.read(parsing.MAX_BYTES + 1)
    digest = hashlib.sha256(data).hexdigest()
    upload.seek(0)
    unknown, rows = parsing.read_csv(upload)
    checked = parsing.validate(user, pipeline, rows)
    batch = ImportBatch.objects.create(
        uploaded_by=user,
        pipeline=pipeline,
        file_name=(getattr(upload, "name", "") or "upload.csv")[:200],
        file_sha256=digest,
        rows=checked,
        total_rows=len(checked),
        valid_rows=sum(1 for r in checked if not r["errors"]),
        result={"unknown_columns": unknown},
    )
    return batch


def previous_import(batch: ImportBatch) -> ImportBatch | None:
    """A confirmed batch with the same file content (same file uploaded again)."""
    return (
        ImportBatch.objects.filter(file_sha256=batch.file_sha256, status=ImportBatch.Status.CONFIRMED)
        .exclude(pk=batch.pk)
        .order_by("-confirmed_at")
        .first()
    )


class AlreadyImported(LeadActionError):
    pass


def confirm_batch(request, batch_id: int) -> tuple[ImportBatch, bool]:
    """Import all valid rows in one transaction. Returns (batch, imported_now).

    Retry-safe: the batch row is locked and must still be in preview, so a repeated or concurrent
    confirm of the same batch returns the first result. A partial unique index allows only one
    confirmed batch per file content, so two batches of the same file confirmed at the same moment
    cannot both import (the second rolls back completely). Each enquiry also gets a deterministic
    creation token. Rows are re-validated against current data and scope, and written with bulk
    inserts so large files stay well inside the request timeout.
    """
    try:
        return _confirm(request, batch_id)
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint == "import_file_confirmed_once":
            raise AlreadyImported("This exact file was already imported. Nothing was imported again.") from exc
        raise


def _confirm(request, batch_id: int) -> tuple[ImportBatch, bool]:
    user = request.user
    with transaction.atomic():
        batch = ImportBatch.objects.select_for_update().filter(pk=batch_id, uploaded_by=user).first()
        if batch is None:
            raise LeadActionError("This import is not available to you.")
        if batch.status == ImportBatch.Status.CONFIRMED:
            return batch, False
        if batch.status != ImportBatch.Status.PREVIEW:
            raise LeadActionError("This import was discarded.")
        if previous_import(batch):
            raise AlreadyImported("This exact file was already imported. Nothing was imported again.")
        pipeline = batch.pipeline
        if not pipeline.is_active:
            raise LeadActionError("The pipeline for this import is switched off.")
        fresh = parsing.validate(user, pipeline, [{k: r[k] for k in ["line", *parsing.COLUMNS]} for r in batch.rows])
        good = [r for r in fresh if not r["errors"]]
        stage = first_open_stage(pipeline)
        now = timezone.now()
        users = {u.pk: u for u in User.objects.filter(pk__in={r["assignee_id"] for r in good if r["assignee_id"]})}
        existing = {
            c.pk: c
            for c in Customer.objects.filter(pk__in={r["existing_customer"] for r in good if r["existing_customer"]})
        }

        # 1. New customers (one per phone in the file), in bulk.
        new_by_phone: dict[str, Customer] = {}
        for r in good:
            if not r["existing_customer"] and r["phone_n"] not in new_by_phone:
                new_by_phone[r["phone_n"]] = Customer(
                    name=r["name"],
                    phone=r["phone_n"],
                    alt_phone=r["alt_n"],
                    email=r["email"],
                    city=r["city"],
                    notes=r["notes"],
                    branch_id=r["branch_id"],
                    assigned_to=users.get(r["assignee_id"], user),
                    created_by=user,
                )
        Customer.objects.bulk_create(new_by_phone.values())

        # 2. Enquiries.
        leads = []
        for r in good:
            customer = existing.get(r["existing_customer"]) or new_by_phone[r["phone_n"]]
            leads.append(
                Lead(
                    customer=customer,
                    pipeline=pipeline,
                    stage=stage,
                    status=Lead.Status.OPEN,
                    branch_id=r["branch_id"],
                    assigned_to=users.get(r["assignee_id"], user),
                    created_by=user,
                    source=r["source_n"],
                    requirement=r["looking_for"][:200],
                    last_activity_at=now,
                    creation_token=uuid.uuid5(NS, f"{batch.pk}:{r['line']}"),
                )
            )
        Lead.objects.bulk_create(leads)

        # 3. Timeline, travel details, first follow-ups.
        activities, travels, followups = [], [], []
        for r, lead in zip(good, leads, strict=True):
            activities.append(
                Activity(
                    lead=lead,
                    kind=Activity.Kind.CREATED,
                    actor=user,
                    body=r["notes"],
                    created_at=now,
                    data={"source": lead.get_source_display(), "stage": stage.name, "import_batch": batch.pk},
                )
            )
            if r["travel"]:
                t = r["travel"]
                travels.append(
                    TravelEnquiry(
                        lead=lead,
                        destination=t["destination"],
                        departure_city=t["departure_city"] or "",
                        travel_start=t["travel_start"],
                        travel_end=t["travel_end"],
                        travellers=int(t["travellers"] or 1),
                        budget=Decimal(t["budget"]) if t["budget"] else None,
                    )
                )
            if r["followup"]:
                due = timezone.make_aware(dt.datetime.combine(dt.date.fromisoformat(r["followup"]), dt.time(11, 0)))
                due = max(due, now)
                followups.append(
                    FollowUp(
                        lead=lead,
                        branch_id=lead.branch_id,
                        assigned_to_id=lead.assigned_to_id,
                        due_at=due,
                        channel="call",
                        purpose="Imported enquiry",
                        created_by=user,
                    )
                )
                activities.append(
                    Activity(
                        lead=lead,
                        kind=Activity.Kind.FOLLOWUP_SET,
                        actor=user,
                        body="Imported enquiry",
                        created_at=now,
                        data={"due": timezone.localtime(due).strftime("%d %b %Y %H:%M"), "channel": "Phone call"},
                    )
                )
        TravelEnquiry.objects.bulk_create(travels)
        FollowUp.objects.bulk_create(followups)
        Activity.objects.bulk_create(activities)

        batch.status = ImportBatch.Status.CONFIRMED
        batch.confirmed_at = now
        batch.result = {
            **batch.result,
            "customers_created": len(new_by_phone),
            "attached_to_existing": len(good) - len(new_by_phone),
            "enquiries_created": len(leads),
            "followups": len(followups),
            "skipped": len(fresh) - len(good),
        }
        batch.rows = []  # personal data now lives in the created records only
        batch.save(update_fields=["status", "confirmed_at", "result", "rows"])
        record_event(
            request,
            "import.confirmed",
            target=batch,
            changes={k: [None, v] for k, v in batch.result.items() if k != "unknown_columns"},
        )
    return batch, True


def discard_batch(request, batch_id: int) -> bool:
    """Discard a preview batch. Atomic conditional update: a batch that was confirmed in the
    meantime is never overwritten. Returns False if it was no longer in preview."""
    updated = ImportBatch.objects.filter(
        pk=batch_id, uploaded_by=request.user, status=ImportBatch.Status.PREVIEW
    ).update(status=ImportBatch.Status.DISCARDED, rows=[])
    if updated:
        record_event(request, "import.discarded", target=ImportBatch.objects.get(pk=batch_id))
    return bool(updated)


def purge_stale_previews(days: int = 7) -> int:
    """Clear uploaded rows of preview batches older than ``days`` (never confirmed or discarded)."""
    cutoff = timezone.now() - dt.timedelta(days=days)
    return ImportBatch.objects.filter(status=ImportBatch.Status.PREVIEW, created_at__lt=cutoff).update(
        status=ImportBatch.Status.DISCARDED, rows=[]
    )
