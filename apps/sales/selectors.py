"""Deal and payment queries. Visibility follows the enquiry (leads_for)."""

from __future__ import annotations

from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Q, QuerySet, Sum, Value
from django.db.models.functions import Coalesce

from apps.leads.selectors import leads_for

from .models import Deal, Payment

ZERO = Value(Decimal("0.00"), output_field=DecimalField(max_digits=12, decimal_places=2))


def deals_for(user) -> QuerySet[Deal]:
    return Deal.objects.filter(lead__in=leads_for(user).values("pk"))


def with_balance(qs: QuerySet[Deal]) -> QuerySet[Deal]:
    """Annotate ``received`` (sum of non-void payments) and ``pending`` (amount − received)."""
    received = Coalesce(Sum("payments__amount", filter=Q(payments__is_void=False)), ZERO)
    return qs.annotate(received=received).annotate(
        pending=ExpressionWrapper(
            F("amount") - F("received"), output_field=DecimalField(max_digits=12, decimal_places=2)
        )
    )


def balance_of(deal: Deal) -> tuple[Decimal, Decimal]:
    """(received, pending) for one deal, computed from saved, non-void payment entries."""
    received = Payment.objects.filter(deal=deal, is_void=False).aggregate(s=Coalesce(Sum("amount"), ZERO))["s"]
    return received, deal.amount - received
