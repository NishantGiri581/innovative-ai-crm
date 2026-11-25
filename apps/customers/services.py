"""Customer write operations. Each runs in one transaction with its audit event."""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import model_changes, record_event

from .forms import can_reassign
from .models import Customer

TRACKED_FIELDS = ["name", "phone", "alt_phone", "email", "city", "address", "notes", "branch", "assigned_to"]


class MergeError(Exception):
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
            if not can_reassign(actor):
                customer.assigned_to = actor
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


def update_customer(request, form, before: dict) -> Customer:
    with transaction.atomic():
        customer = form.save()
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
    with transaction.atomic():
        locked = {
            c.pk: c for c in allowed_qs.select_for_update().filter(pk__in=[primary_id, duplicate_id]).order_by("pk")
        }
        primary, duplicate = locked.get(primary_id), locked.get(duplicate_id)
        if primary is None or duplicate is None:
            raise MergeError("One of these customers is not available to you.")
        if primary.is_merged or duplicate.is_merged:
            raise MergeError("One of these customers has already been merged.")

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

        # Later phases move related records (enquiries, follow-ups) here, in this transaction.
        Customer.objects.filter(merged_into=duplicate).update(merged_into=primary)
        duplicate.merged_into = primary
        duplicate.merged_at = timezone.now()
        duplicate.save(update_fields=["merged_into", "merged_at", "updated_at"])

        record_event(
            request,
            "customer.merged",
            target=primary,
            branch=primary.branch,
            changes={"merged_customer": [f"#{duplicate.pk} {duplicate.name}", None], "filled_fields": [None, filled]},
        )
    return primary
