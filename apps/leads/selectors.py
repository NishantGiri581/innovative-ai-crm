"""Permission-scoped lead queries. All lead reads go through here."""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.accounts.permissions import scope_records
from apps.customers.phone import search_digits

from .models import Lead, Pipeline, Stage


def leads_for(user) -> QuerySet[Lead]:
    return scope_records(user, Lead.objects.all())


def search_leads(qs: QuerySet[Lead], query: str) -> QuerySet[Lead]:
    query = (query or "").strip()
    if not query:
        return qs
    if search_digits(query):
        # Resolve matching customers first (indexed phone search), then their leads.
        from apps.customers.models import Customer
        from apps.customers.selectors import search_customers

        return qs.filter(customer_id__in=search_customers(Customer.objects.all(), query).values("pk"))
    return qs.filter(Q(customer__name__icontains=query) | Q(requirement__icontains=query))


def active_pipelines() -> QuerySet[Pipeline]:
    return Pipeline.objects.filter(is_active=True).order_by("-is_default", "name")


def default_pipeline() -> Pipeline | None:
    return active_pipelines().first()


def open_stages(pipeline: Pipeline) -> QuerySet[Stage]:
    return pipeline.stages.filter(kind=Stage.Kind.OPEN, is_active=True).order_by("position", "id")
