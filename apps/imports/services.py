"""Create a preview batch, and confirm it exactly once (retry-safe)."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.services import record_event
from apps.customers.models import Customer
from apps.followups.services import schedule_in_transaction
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


def confirm_batch(request, batch_id: int) -> tuple[ImportBatch, bool]:
    """Import all valid rows in one transaction. Returns (batch, imported_now).

    Retry-safe: the batch row is locked and must still be in preview, so a repeated or
    concurrent confirm returns the first result; each enquiry also gets a deterministic
    creation token (unique column), so even a bypassed status check cannot insert twice.
    Rows are re-validated at confirm time against the current data and scope.
    """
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
            raise LeadActionError("This exact file was already imported. Nothing was imported again.")
        pipeline = batch.pipeline
        if not pipeline.is_active:
            raise LeadActionError("The pipeline for this import is switched off.")
        fresh = parsing.validate(user, pipeline, [{k: r[k] for k in ["line", *parsing.COLUMNS]} for r in batch.rows])
        stage = first_open_stage(pipeline)
        now = timezone.now()
        created_customers = attached = created_leads = followups = skipped = 0
        new_by_phone: dict[str, Customer] = {}
        for row in fresh:
            if row["errors"]:
                skipped += 1
                continue
            assignee = User.objects.get(pk=row["assignee_id"]) if row["assignee_id"] else user
            if row["existing_customer"]:
                customer = Customer.objects.get(pk=row["existing_customer"])
                attached += 1
            elif row["phone_n"] in new_by_phone:
                customer = new_by_phone[row["phone_n"]]
                attached += 1
            else:
                customer = Customer.objects.create(
                    name=row["name"],
                    phone=row["phone_n"],
                    alt_phone=row["alt_n"],
                    email=row["email"].lower(),
                    city=row["city"],
                    notes=row["notes"],
                    branch_id=row["branch_id"],
                    assigned_to=assignee,
                    created_by=user,
                )
                new_by_phone[row["phone_n"]] = customer
                created_customers += 1
            lead = Lead.objects.create(
                customer=customer,
                pipeline=pipeline,
                stage=stage,
                status=Lead.Status.OPEN,
                branch_id=row["branch_id"],
                assigned_to=assignee,
                created_by=user,
                source=row["source_n"],
                requirement=row["looking_for"][:200],
                last_activity_at=now,
                creation_token=uuid.uuid5(NS, f"{batch.pk}:{row['line']}"),
            )
            created_leads += 1
            Activity.objects.create(
                lead=lead,
                kind=Activity.Kind.CREATED,
                actor=user,
                body=row["notes"],
                data={"source": lead.get_source_display(), "stage": stage.name, "import_batch": batch.pk},
            )
            if row["travel"]:
                t = row["travel"]
                TravelEnquiry.objects.create(
                    lead=lead,
                    destination=t["destination"],
                    departure_city=t["departure_city"] or "",
                    travel_start=t["travel_start"],
                    travel_end=t["travel_end"],
                    travellers=int(t["travellers"] or 1),
                    budget=Decimal(t["budget"]) if t["budget"] else None,
                )
            if row["followup"]:
                due = timezone.make_aware(dt.datetime.combine(dt.date.fromisoformat(row["followup"]), dt.time(11, 0)))
                schedule_in_transaction(request, lead, due_at=max(due, now), channel="call", purpose="Imported enquiry")
                followups += 1
        batch.status = ImportBatch.Status.CONFIRMED
        batch.confirmed_at = now
        batch.result = {
            **batch.result,
            "customers_created": created_customers,
            "attached_to_existing": attached,
            "enquiries_created": created_leads,
            "followups": followups,
            "skipped": skipped,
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
