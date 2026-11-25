"""Permission-scoped customer queries. All customer reads go through here."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db.models import Q, QuerySet

from apps.accounts.permissions import scope_records

from .models import Customer
from .phone import normalize_phone, search_digits


def customers_for(user, *, include_merged: bool = False) -> QuerySet[Customer]:
    """Customers the user may see: their own scope, plus customers of enquiries in their scope.

    A customer whose home branch is A can enquire at branch B; B's manager and the assigned
    salesperson then need to see that customer.
    """
    from apps.accounts.permissions import is_owner
    from apps.leads.models import Lead  # local import: leads depends on customers

    qs = Customer.objects.all() if include_merged else Customer.objects.active()
    if is_owner(user):
        return qs  # owners see everything; skip the subqueries (keeps the recency index usable)
    own = scope_records(user, qs)
    via_leads = scope_records(user, Lead.objects.all()).values("customer_id")
    return qs.filter(Q(pk__in=own.values("pk")) | Q(pk__in=via_leads))


def customers_owned_by(user, *, include_merged: bool = False) -> QuerySet[Customer]:
    """Strict scope for changing a customer (edit, merge, duplicate review): own branches /
    own assignments only — not customers visible merely through an enquiry."""
    qs = Customer.objects.all() if include_merged else Customer.objects.active()
    return scope_records(user, qs)


def search_customers(qs: QuerySet[Customer], query: str) -> QuerySet[Customer]:
    """Search by phone (exact or partial digits), email, or name.

    Each branch uses an index (see Customer.Meta.indexes and docs/performance.md):
    full number -> btree equality; 4+ digits -> trigram LIKE; '@' -> email btree;
    otherwise name trigram ILIKE.
    """
    query = (query or "").strip()
    if not query:
        return qs
    digits = search_digits(query)
    if digits:
        try:
            full = normalize_phone(query)
        except ValidationError:
            full = None
        if full:
            return qs.filter(Q(phone=full) | Q(alt_phone=full))
        return qs.filter(Q(phone__contains=digits) | Q(alt_phone__contains=digits))
    if "@" in query:
        return qs.filter(email=query.lower())
    return qs.filter(name__icontains=query)


def phone_matches(phones, *, exclude_pk=None) -> QuerySet[Customer]:
    """All active customers (unscoped) whose phone or alt phone is one of ``phones``.

    Callers must split the result into in-scope and out-of-scope matches before
    showing anything; out-of-scope matches may only be reported as a count.
    """
    phones = [p for p in phones if p]
    if not phones:
        return Customer.objects.none()
    qs = Customer.objects.active().filter(Q(phone__in=phones) | Q(alt_phone__in=phones))
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    return qs


def split_by_scope(user, matches: QuerySet[Customer]):
    """Return (visible list, hidden count) for a set of matching customers."""
    visible_ids = set(customers_for(user).filter(pk__in=matches.values("pk")).values_list("pk", flat=True))
    visible = [c for c in matches.select_related("branch", "assigned_to") if c.pk in visible_ids]
    hidden_count = matches.exclude(pk__in=visible_ids).count()
    return visible, hidden_count
