"""Customer write operations. Each runs in one transaction with its audit event."""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import model_changes, record_event

from .models import Customer

TRACKED_FIELDS = ["name", "phone", "alt_phone", "email", "city", "address", "notes", "branch", "assigned_to"]


class MergeError(Exception):
    pass


class StaleEditError(Exception):
    pass


def find_by_token(user, token) -> Customer | None:
    if not token:
        return None
    return Customer.objects.filter(creation_token=token, created_by=user).first()


def create_customer(request, form) -> tuple[Customer, bool]:
    """Create from a valid CustomerForm. Returns (customer, created).

    A repeated submit of the same form (double click, browser retry) carries the
    same ``creation_token`` and returns the customer created the first time.
    """
    actor = request.user
    token = form.cleaned_data.get("creation_token")
    if token:
        existing = Customer.objects.filter(creation_token=token, created_by=actor).first()
        if existing:
            return existing, False
    try:
        with transaction.atomic():
            customer = form.save(commit=False)
            customer.created_by = actor
            form.apply_owner_defaults(customer)
            customer.creation_token = token
            customer.save()
            record_event(
                request,
                "customer.created",
                target=customer,
                branch=customer.branch,
                changes={"assigned_to": [None, str(customer.assigned_to)]},
            )
    except IntegrityError:
        if token:
            existing = Customer.objects.filter(creation_token=token, created_by=actor).first()
            if existing:
                return existing, False
        raise
    return customer, True


def snapshot(customer: Customer) -> dict:
    return {f: getattr(customer, f) for f in TRACKED_FIELDS}


def update_customer(request, form, scoped_qs) -> Customer:
    """Apply a valid edit under a row lock, refusing stale forms.

    The form carries the ``updated_at`` it was rendered with. If the row changed since
    (another edit, a merge), nothing is saved, so newer data is never overwritten.
    Only the fields on the form are written.
    """
    with transaction.atomic():
        customer = scoped_qs.select_for_update().filter(pk=form.instance.pk).first()
        if customer is None or customer.is_merged:
            raise StaleEditError("This customer was merged or is no longer available to you. Nothing was saved.")
        if form.cleaned_data.get("version") != customer.updated_at.isoformat():
            raise StaleEditError(
                "Someone else changed this customer while you were editing, so your changes were not saved. "
                "Check the latest details and edit again."
            )
        before = snapshot(customer)
        fields = [f for f in TRACKED_FIELDS if f in form.fields]
        for f in fields:
            setattr(customer, f, form.cleaned_data[f])
        customer.save(update_fields=[*fields, "updated_at"])
        changes = model_changes(before, customer, TRACKED_FIELDS)
        if changes:
            action = "customer.reassigned" if {"branch", "assigned_to"} & changes.keys() else "customer.updated"
            # Notes and address can be long; record that they changed, not their full text.
            for long_field in ("notes", "address"):
                if long_field in changes:
                    changes[long_field] = ["(changed)", "(changed)"]
            record_event(request, action, target=customer, branch=customer.branch, changes=changes)
    return customer


def merge_customers(request, primary_id: int, duplicate_id: int, allowed_qs) -> Customer:
    """Merge ``duplicate`` into ``primary``. Both must be in ``allowed_qs`` (the caller's scope).

    The duplicate is kept (marked merged) for history; it disappears from lists and
    its page redirects to the primary.
    """
    if primary_id == duplicate_id:
        raise MergeError("Choose two different customers.")
    if not isinstance(primary_id, int) or not isinstance(duplicate_id, int):
        raise MergeError("Invalid merge request.")
    with transaction.atomic():
        locked = {
            c.pk: c for c in allowed_qs.select_for_update().filter(pk__in=[primary_id, duplicate_id]).order_by("pk")
        }
        primary, duplicate = locked.get(primary_id), locked.get(duplicate_id)
        if primary is None or duplicate is None:
            raise MergeError("One of these customers is not available to you.")
        if primary.is_merged or duplicate.is_merged:
            raise MergeError("One of these customers has already been merged.")
        shared = ({primary.phone, primary.alt_phone} & {duplicate.phone, duplicate.alt_phone}) - {""}
        if not shared:
            raise MergeError("These customers do not share a phone number, so they cannot be merged here.")

        # Consent and travel records belong to the original customer and cannot be transferred by merging.
        from apps.travel.models import CustomerTravelDocument, TravelInsurance, VisaApplication

        if any(
            model.objects.filter(customer=duplicate).exists()
            for model in (VisaApplication, TravelInsurance, CustomerTravelDocument)
        ):
            raise MergeError("This duplicate has travel tracking records and cannot be merged away.")

        filled = []
        for field in ("email", "city", "address"):
            if not getattr(primary, field) and getattr(duplicate, field):
                setattr(primary, field, getattr(duplicate, field))
                filled.append(field)
        if not primary.alt_phone:
            candidate = duplicate.phone if duplicate.phone != primary.phone else duplicate.alt_phone
            if candidate and candidate != primary.phone:
                primary.alt_phone = candidate
                filled.append("alt_phone")
        if duplicate.notes:
            header = f"[Merged from {duplicate.name}, #{duplicate.pk}]"
            primary.notes = f"{primary.notes}\n\n{header}\n{duplicate.notes}".strip()
        primary.save()

        from apps.leads.models import Activity, Lead

        moved = list(Lead.objects.filter(customer=duplicate).values_list("pk", flat=True))
        Lead.objects.filter(pk__in=moved).update(customer=primary)
        from apps.sales.models import Deal

        # Includes deals committed by a close-won that held the lead lock while this merge waited.
        moved_deals = Deal.objects.filter(customer=duplicate).update(customer=primary)
        Activity.objects.bulk_create(
            Activity(
                lead_id=pk,
                kind=Activity.Kind.EDITED,
                actor=request.user,
                body=f"Customer record #{duplicate.pk} merged into #{primary.pk}.",
            )
            for pk in moved
        )
        Customer.objects.filter(merged_into=duplicate).update(merged_into=primary)
        duplicate.merged_into = primary
        duplicate.merged_at = timezone.now()
        duplicate.save(update_fields=["merged_into", "merged_at", "updated_at"])

        record_event(
            request,
            "customer.merged",
            target=primary,
            branch=primary.branch,
            changes={
                "merged_customer": [f"#{duplicate.pk} {duplicate.name}", None],
                "filled_fields": [None, filled],
                "moved_enquiries": [None, len(moved)],
                "moved_sales": [None, moved_deals],
            },
        )
        record_event(
            request,
            "customer.merged_away",
            target=duplicate,
            branch=duplicate.branch,
            changes={"merged_into": [None, f"#{primary.pk} {primary.name}"]},
        )
    return primary
