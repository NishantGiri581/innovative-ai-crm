"""Owner/manager dashboard numbers. Every query starts from a permission-scoped queryset.

Definitions (also shown on the page):
* Enquiries     — enquiries created in the date range.
* Won / Lost    — enquiries closed won / lost in the range (closed_at).
* Win rate      — won ÷ (won + lost) for closures in the range.
* Sales value   — sum of active (not cancelled) deals with a sale date in the range.
* Received      — non-void payments received in the range.
* Pending       — outstanding balance on all active deals (not limited to the range).
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.followups.selectors import bucket_counts, followups_for
from apps.leads.models import Lead
from apps.leads.selectors import leads_for
from apps.sales.models import Deal, Payment
from apps.sales.selectors import deals_for, with_balance
from apps.travel.models import TravelCancellation, TravelRefund

from .forms import day_bounds

ZERO = Value(Decimal("0.00"), output_field=DecimalField(max_digits=14, decimal_places=2))


def rate(won: int, lost: int) -> int | None:
    closed = won + lost
    return round(100 * won / closed) if closed else None


def _filtered(qs, *, branch=None, staff=None, branch_field="branch", staff_field="assigned_to"):
    if branch is not None:
        qs = qs.filter(**{branch_field: branch})
    if staff is not None:
        qs = qs.filter(**{staff_field: staff})
    return qs


def summary(user, start: dt.date, end: dt.date, *, branch=None, staff=None) -> dict:
    lo, hi = day_bounds(start, end)
    leads = _filtered(leads_for(user), branch=branch, staff=staff)
    lead_counts = leads.aggregate(
        created=Count("id", filter=Q(created_at__gte=lo, created_at__lt=hi)),
        won=Count("id", filter=Q(status=Lead.Status.WON, closed_at__gte=lo, closed_at__lt=hi)),
        lost=Count("id", filter=Q(status=Lead.Status.LOST, closed_at__gte=lo, closed_at__lt=hi)),
        open=Count("id", filter=Q(status=Lead.Status.OPEN)),
    )
    deals = _filtered(deals_for(user), branch=branch, staff=staff)
    in_range = deals.filter(status=Deal.Status.ACTIVE, won_on__gte=start, won_on__lte=end)
    sales_value = in_range.aggregate(v=Coalesce(Sum("amount"), ZERO))["v"]
    received = Payment.objects.filter(
        deal__in=deals.values("pk"), is_void=False, received_on__gte=start, received_on__lte=end
    ).aggregate(v=Coalesce(Sum("amount"), ZERO))["v"]
    refunds = TravelRefund.objects.filter(cancellation__lead__deal__in=deals.values("pk"))
    refund_totals = refunds.aggregate(
        refunded=Coalesce(Sum("amount", filter=Q(status=TravelRefund.Status.PAID, paid_on__range=(start, end))), ZERO),
        refunds_due=Coalesce(Sum("amount", filter=Q(status=TravelRefund.Status.APPROVED)), ZERO),
    )
    pending = with_balance(deals.filter(status=Deal.Status.ACTIVE)).aggregate(v=Coalesce(Sum(F("pending")), ZERO))["v"]
    followups = bucket_counts(_filtered(followups_for(user), branch=branch, staff=staff))
    return {
        **lead_counts,
        "win_rate": rate(lead_counts["won"], lead_counts["lost"]),
        "sales_count": in_range.count(),
        "sales_value": sales_value,
        "received": received,
        **refund_totals,
        "net_received": received - refund_totals["refunded"],
        "travel_cancellations": TravelCancellation.objects.filter(
            lead__in=leads.values("pk"),
            cancelled_at__gte=lo,
            cancelled_at__lt=hi,
        ).count(),
        "pending": pending,
        "followups": followups,
    }


def by_dimension(user, start, end, *, dimension: str, branch=None, staff=None) -> list[dict]:
    """Per-branch, per-staff or per-source rows. ``dimension`` ∈ {"branch", "assigned_to", "source"}.

    Enquiry counts group by the enquiry's current branch/staff; sales value groups by the deal's
    credited branch/staff (who closed it). Groups that only have sales value are included, so the
    table adds up to the summary.
    """
    from apps.accounts.models import User
    from apps.organizations.models import Branch

    lo, hi = day_bounds(start, end)
    leads = _filtered(leads_for(user), branch=branch, staff=staff)
    rows = {
        r[dimension]: r
        for r in leads.values(dimension).annotate(
            created=Count("id", filter=Q(created_at__gte=lo, created_at__lt=hi)),
            won=Count("id", filter=Q(status=Lead.Status.WON, closed_at__gte=lo, closed_at__lt=hi)),
            lost=Count("id", filter=Q(status=Lead.Status.LOST, closed_at__gte=lo, closed_at__lt=hi)),
            open=Count("id", filter=Q(status=Lead.Status.OPEN)),
        )
    }
    deal_dim = {"branch": "branch", "assigned_to": "assigned_to", "source": "lead__source"}[dimension]
    values = dict(
        _filtered(deals_for(user), branch=branch, staff=staff)
        .filter(status=Deal.Status.ACTIVE, won_on__gte=start, won_on__lte=end)
        .values(deal_dim)
        .annotate(v=Sum("amount"))
        .values_list(deal_dim, "v")
    )
    keys = {k for k, r in rows.items() if r["created"] or r["won"] or r["lost"] or r["open"]} | set(values)
    if dimension == "branch":
        names = {b.pk: b.name for b in Branch.objects.filter(pk__in=keys)}
    elif dimension == "assigned_to":
        names = {u.pk: str(u) for u in User.objects.filter(pk__in=keys)}
    else:
        names = dict(Lead.Source.choices)
    out = []
    for k in keys:
        r = rows.get(k, {"created": 0, "won": 0, "lost": 0, "open": 0})
        out.append({**r, "name": names.get(k, "—"), "win_rate": rate(r["won"], r["lost"]), "value": values.get(k)})
    return sorted(out, key=lambda r: str(r["name"]).lower())


def stage_funnel(user, pipeline, *, branch=None, staff=None) -> list[dict]:
    counts = dict(
        _filtered(leads_for(user), branch=branch, staff=staff)
        .filter(pipeline=pipeline, status=Lead.Status.OPEN)
        .values_list("stage")
        .annotate(n=Count("id"))
        .values_list("stage", "n")
    )
    stages = pipeline.stages.filter(kind="open", is_active=True).order_by("position")
    total = max(counts.values(), default=0)
    return [
        {"stage": s, "count": counts.get(s.pk, 0), "pct": round(100 * counts.get(s.pk, 0) / total) if total else 0}
        for s in stages
    ]


# ---------------------------------------------------------------- Tour & Travel


def travel_views(user, *, branch=None, staff=None, limit=10) -> dict:
    """Actionable travel lists. Trip dates come from the booking (the source of truth once booked).

    Scoped with join conditions (``record_scope_q``) rather than ``IN (subquery)`` — same rule as
    ``leads_for``, but PostgreSQL plans it far better on large tables (see docs/performance.md).
    """
    from apps.accounts.permissions import record_scope_q
    from apps.travel.models import TravelBooking

    def scope(prefix):
        q = record_scope_q(user, prefix) & Q(**{f"{prefix}pipeline__preset": "travel"})
        if branch is not None:
            q &= Q(**{f"{prefix}branch": branch})
        if staff is not None:
            q &= Q(**{f"{prefix}assigned_to": staff})
        return q

    today = timezone.localdate()
    leads = Lead.objects.filter(scope(""))
    week_ago = timezone.now() - dt.timedelta(days=7)
    new = leads.filter(status=Lead.Status.OPEN, created_at__gte=week_ago).select_related("customer", "travel", "stage")
    quotes = (
        leads.filter(status=Lead.Status.OPEN, travel__quoted_amount__isnull=False)
        .select_related("customer", "travel", "stage", "assigned_to")
        .order_by("travel__quote_shared_on")
    )
    confirmed = TravelBooking.objects.filter(
        scope("deal__lead__"),
        status=TravelBooking.Status.CONFIRMED,
        deal__status=Deal.Status.ACTIVE,
    )
    upcoming = (
        confirmed.filter(trip_start__gte=today, trip_start__lte=today + dt.timedelta(days=30))
        .select_related("deal__customer", "deal__lead")
        .order_by("trip_start")
    )
    active_deals = with_balance(
        Deal.objects.filter(
            scope("lead__"),
            status=Deal.Status.ACTIVE,
            booking__status__in=(TravelBooking.Status.CONFIRMED, TravelBooking.Status.COMPLETED),
        )
    ).filter(pending__gt=0)
    pending_list = active_deals.select_related("customer", "booking").order_by("booking__trip_start")
    followups = bucket_counts(
        _filtered(followups_for(user), branch=branch, staff=staff).filter(lead__pipeline__preset="travel")
    )
    confirmed_totals = confirmed.aggregate(n=Count("pk"), v=Coalesce(Sum("deal__amount"), ZERO))
    pending_totals = active_deals.aggregate(n=Count("pk"), v=Coalesce(Sum(F("pending")), ZERO))
    return {
        "new_count": new.count(),
        "new": new.order_by("-created_at")[:limit],
        "quotes_count": quotes.count(),
        "quotes": quotes[:limit],
        "confirmed_count": confirmed_totals["n"],
        "confirmed_value": confirmed_totals["v"],
        "upcoming_count": upcoming.count(),
        "upcoming": upcoming[:limit],
        "pending_count": pending_totals["n"],
        "pending_total": pending_totals["v"],
        "pending": pending_list[:limit],
        "followups": followups,
    }
