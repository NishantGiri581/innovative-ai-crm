"""Deal and payment queries. Visibility follows the enquiry (leads_for)."""

from __future__ import annotations

from decimal import Decimal

from django.db.models import Case, DecimalField, F, OuterRef, QuerySet, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce

from apps.leads.selectors import leads_for

from .models import Deal, Payment

ZERO = Value(Decimal("0.00"), output_field=DecimalField(max_digits=12, decimal_places=2))


def deals_for(user) -> QuerySet[Deal]:
    return Deal.objects.filter(lead__in=leads_for(user).values("pk"))


def with_balance(qs: QuerySet[Deal]) -> QuerySet[Deal]:
    """Annotate gross received, paid refunds, net received and remaining collectible balance.

    Uses a correlated subquery (not a JOIN + GROUP BY), so the result can be filtered, ordered
    and aggregated again (e.g. total pending across deals) and does not multiply other joins.
    """
    from apps.travel.models import TravelRefund

    paid = (
        Payment.objects.filter(deal=OuterRef("pk"), is_void=False)
        .order_by()
        .values("deal")
        .annotate(s=Sum("amount"))
        .values("s")
    )
    payout = TravelRefund.objects.filter(
        cancellation__lead_id=OuterRef("lead_id"), status=TravelRefund.Status.PAID
    ).values("amount")
    money = DecimalField(max_digits=12, decimal_places=2)
    return qs.annotate(
        received=Coalesce(Subquery(paid, output_field=money), ZERO),
        refunded=Coalesce(Subquery(payout, output_field=money), ZERO),
    ).annotate(
        pending=Case(
            When(status=Deal.Status.ACTIVE, then=F("amount") - F("received")), default=ZERO, output_field=money
        ),
        net_received=F("received") - F("refunded"),
    )


def balance_of(deal: Deal) -> tuple[Decimal, Decimal]:
    """(received, pending) for one deal, computed from saved, non-void payment entries."""
    received = Payment.objects.filter(deal=deal, is_void=False).aggregate(s=Coalesce(Sum("amount"), ZERO))["s"]
    return received, deal.amount - received if deal.is_active else Decimal("0.00")
