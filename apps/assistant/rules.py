"""Rule-based offline CRM assistant.

No language model and no network: each supported question is a fixed, permission-scoped,
read-only database query. Free text is matched to a question by keywords. Every answer shows
the rule used and the records behind it.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from apps.followups.models import FollowUp
from apps.followups.selectors import bucket_filter, followups_for
from apps.leads.models import Lead
from apps.leads.selectors import leads_for
from apps.sales.money import format_money

LIMIT = 25


@dataclass
class Answer:
    title: str
    rule: str
    count: int
    rows: list[dict] = field(default_factory=list)
    empty: str = "Nothing found."


def _lead_row(lead, detail, when=""):
    return {
        "url": reverse("leads:detail", args=[lead.pk]),
        "label": lead.customer.name,
        "detail": detail,
        "when": when,
        "who": str(lead.assigned_to),
    }


def _what(lead):
    travel = getattr(lead, "travel", None) if lead.pipeline.is_travel else None
    return f"{travel.destination} · {travel.travellers} pax" if travel else (lead.requirement or lead.pipeline.name)


def overdue_followups(user) -> Answer:
    qs = (
        followups_for(user)
        .filter(bucket_filter("overdue"))
        .select_related("lead__customer", "lead__pipeline", "lead__travel", "assigned_to")
        .order_by("due_at")
    )
    rows = [
        {
            "url": reverse("leads:detail", args=[f.lead_id]),
            "label": f.lead.customer.name,
            "detail": f"{_what(f.lead)} · {f.purpose or f.get_channel_display()}",
            "when": timezone.localtime(f.due_at).strftime("due %d %b %H:%M"),
            "who": str(f.assigned_to),
        }
        for f in qs[:LIMIT]
    ]
    return Answer(
        "Overdue follow-ups",
        "Pending follow-ups due before today, oldest first.",
        qs.count(),
        rows,
        "No overdue follow-ups. Well done!",
    )


def stale_enquiries(user) -> Answer:
    cutoff = timezone.now() - dt.timedelta(days=7)
    qs = (
        leads_for(user)
        .filter(status=Lead.Status.OPEN, last_activity_at__lt=cutoff)
        .select_related("customer", "pipeline", "travel", "assigned_to", "stage")
        .order_by("last_activity_at")
    )
    rows = [
        _lead_row(
            lead,
            f"{_what(lead)} · {lead.stage.name}",
            timezone.localtime(lead.last_activity_at).strftime("last activity %d %b"),
        )
        for lead in qs[:LIMIT]
    ]
    return Answer(
        "Enquiries with no activity this week",
        "Open enquiries with no note, call, stage change or other activity in the last 7 days.",
        qs.count(),
        rows,
        "Every open enquiry had activity in the last 7 days.",
    )


def next_actions(user) -> Answer:
    """The user's own work first: their overdue and today's follow-ups, then their open
    enquiries that have no follow-up scheduled."""
    mine = followups_for(user).filter(assigned_to=user)
    due = (
        (mine.filter(bucket_filter("overdue")) | mine.filter(bucket_filter("today")))
        .select_related("lead__customer", "lead__pipeline", "lead__travel")
        .order_by("due_at")
    )
    pending = FollowUp.objects.filter(lead=OuterRef("pk"), status=FollowUp.Status.PENDING)
    unplanned = (
        leads_for(user)
        .filter(assigned_to=user, status=Lead.Status.OPEN)
        .exclude(Exists(pending))
        .select_related("customer", "pipeline", "travel", "assigned_to", "stage")
        .order_by("last_activity_at")
    )
    rows = [
        {
            "url": reverse("leads:detail", args=[f.lead_id]),
            "label": f.lead.customer.name,
            "detail": f"{f.get_channel_display()}: {f.purpose or _what(f.lead)}",
            "when": timezone.localtime(f.due_at).strftime("%d %b %H:%M"),
            "who": "overdue" if f.due_at < timezone.now() else "today",
        }
        for f in due[:LIMIT]
    ]
    rows += [
        _lead_row(lead, f"{_what(lead)} · no follow-up scheduled", "plan next step")
        for lead in unplanned[: max(0, LIMIT - len(rows))]
    ]
    return Answer(
        "Your next actions",
        "Your overdue and today's follow-ups (earliest first), then your open enquiries with no follow-up.",
        due.count() + unplanned.count(),
        rows,
        "You have nothing due. Add follow-ups to your enquiries.",
    )


def no_followup(user) -> Answer:
    pending = FollowUp.objects.filter(lead=OuterRef("pk"), status=FollowUp.Status.PENDING)
    qs = (
        leads_for(user)
        .filter(status=Lead.Status.OPEN)
        .exclude(Exists(pending))
        .select_related("customer", "pipeline", "travel", "assigned_to", "stage")
        .order_by("last_activity_at")
    )
    rows = [_lead_row(lead, f"{_what(lead)} · {lead.stage.name}") for lead in qs[:LIMIT]]
    return Answer(
        "Open enquiries without a follow-up",
        "Open enquiries that have no pending follow-up.",
        qs.count(),
        rows,
        "Every open enquiry has a follow-up scheduled.",
    )


def departures_this_week(user) -> Answer:
    from apps.travel.models import TravelBooking

    today = timezone.localdate()
    qs = (
        TravelBooking.objects.filter(
            deal__lead__in=leads_for(user).values("pk"),
            status=TravelBooking.Status.CONFIRMED,
            trip_start__gte=today,
            trip_start__lte=today + dt.timedelta(days=7),
        )
        .select_related("deal__customer", "deal__assigned_to")
        .order_by("trip_start")
    )
    rows = [
        {
            "url": reverse("leads:detail", args=[b.deal.lead_id]),
            "label": b.deal.customer.name,
            "detail": f"{b.destination} · {b.travellers} pax · {b.reference}",
            "when": b.trip_start.strftime("departs %a %d %b"),
            "who": str(b.deal.assigned_to),
        }
        for b in qs[:LIMIT]
    ]
    return Answer(
        "Trips departing this week",
        "Confirmed bookings with a trip start date in the next 7 days.",
        qs.count(),
        rows,
        "No confirmed trips depart in the next 7 days.",
    )


def pending_balances(user) -> Answer:
    from apps.sales.models import Deal
    from apps.sales.selectors import deals_for, with_balance
    from apps.travel.models import TravelBooking

    qs = (
        with_balance(deals_for(user).filter(status=Deal.Status.ACTIVE, booking__status=TravelBooking.Status.CONFIRMED))
        .filter(pending__gt=0)
        .select_related("customer", "booking", "assigned_to")
        .order_by("booking__trip_start")
    )
    rows = [
        {
            "url": reverse("leads:detail", args=[d.lead_id]),
            "label": d.customer.name,
            "detail": f"{d.booking.destination} · paid {format_money(d.received)} of {format_money(d.amount)}",
            "when": f"pending {format_money(d.pending)} · departs {d.booking.trip_start:%d %b}",
            "who": str(d.assigned_to),
        }
        for d in qs[:LIMIT]
    ]
    return Answer(
        "Active bookings with a pending balance",
        "Confirmed (not cancelled) bookings where the package amount is more than the payments received.",
        qs.count(),
        rows,
        "All active bookings are fully paid.",
    )


# (key, label, function, {keyword: weight}). Nouns that identify the subject weigh more than
# time words, so "trips this week" means departures and "overdue payments" means balances.
QUESTIONS = [
    (
        "overdue",
        "Which follow-ups are overdue?",
        overdue_followups,
        {"overdue": 3, "late": 2, "missed": 3, "follow-up": 2, "follow-ups": 2, "followup": 2, "followups": 2},
    ),
    (
        "stale",
        "Which leads have had no activity this week?",
        stale_enquiries,
        {"activity": 3, "inactive": 4, "stale": 4, "untouched": 4, "cold": 3, "leads": 1, "enquiries": 1},
    ),
    (
        "next",
        "What are my next actions?",
        next_actions,
        {"next": 3, "actions": 3, "action": 3, "todo": 3, "to-do": 3, "my": 1, "should": 1},
    ),
    (
        "unplanned",
        "Which open enquiries have no follow-up?",
        no_followup,
        {"unplanned": 4, "without": 3, "no follow-up": 5, "no followup": 5, "unscheduled": 4},
    ),
    (
        "departures",
        "Which trips depart this week?",
        departures_this_week,
        {"trip": 4, "trips": 4, "depart": 4, "departs": 4, "departure": 4, "departures": 4, "leaving": 3, "travel": 2},
    ),
    (
        "balances",
        "Which active bookings have a pending balance?",
        pending_balances,
        {
            "balance": 4,
            "balances": 4,
            "payment": 4,
            "payments": 4,
            "unpaid": 4,
            "outstanding": 4,
            "due amount": 4,
            "pending balance": 5,
            "bookings": 2,
        },
    ),
]


def match(text: str) -> str | None:
    """Map free text to a question key by whole-word keyword weights. None when nothing fits."""
    t = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not t:
        return None
    best, score = None, 0
    for key, label, _fn, words in QUESTIONS:
        s = sum(w for word, w in words.items() if re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", t))
        if t.rstrip("?") == label.lower().rstrip("?"):
            s += 100
        if s > score:
            best, score = key, s
    return best if score >= 3 else None


def answer(user, key: str) -> Answer | None:
    for k, _label, fn, _words in QUESTIONS:
        if k == key:
            return fn(user)
    return None
