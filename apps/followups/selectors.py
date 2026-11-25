"""Permission-scoped follow-up queries and the overdue / today / upcoming buckets.

Day boundaries use the installation's local time zone (``TIME_ZONE``, India by default):
* overdue  — pending, due before the start of today
* today    — pending, due at any time today (including earlier today)
* upcoming — pending, due in the next 7 days after today
* done     — completed today
"""

from __future__ import annotations

import datetime as dt

from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from apps.accounts.permissions import scope_records

from .models import FollowUp

BUCKETS = ("overdue", "today", "upcoming", "done")
UPCOMING_DAYS = 7


def followups_for(user) -> QuerySet[FollowUp]:
    return scope_records(user, FollowUp.objects.all())


def day_start(now=None) -> dt.datetime:
    """Start of the local day, correct even in zones where 00:00 is skipped by a DST change."""
    local = timezone.localtime(now or timezone.now())
    tz = timezone.get_current_timezone()
    naive = dt.datetime.combine(local.date(), dt.time.min)
    for minutes in range(0, 180, 15):  # first existing local time on/after midnight
        candidate = naive + dt.timedelta(minutes=minutes)
        aware = candidate.replace(tzinfo=tz)
        # Round-trip through UTC: astimezone() to the *same* zone returns the value unchanged.
        if aware.astimezone(dt.UTC).astimezone(tz).replace(tzinfo=None) == candidate:
            return aware
    return timezone.make_aware(naive)


def bucket_filter(bucket: str, now=None) -> Q:
    start = day_start(now)
    tomorrow = start + dt.timedelta(days=1)
    pending = Q(status=FollowUp.Status.PENDING)
    if bucket == "overdue":
        return pending & Q(due_at__lt=start)
    if bucket == "today":
        return pending & Q(due_at__gte=start, due_at__lt=tomorrow)
    if bucket == "upcoming":
        return pending & Q(due_at__gte=tomorrow, due_at__lt=tomorrow + dt.timedelta(days=UPCOMING_DAYS))
    if bucket == "done":
        return Q(status=FollowUp.Status.DONE, completed_at__gte=start)
    raise ValueError(bucket)


def bucket_counts(qs: QuerySet[FollowUp], now=None) -> dict[str, int]:
    """All four counts in one query.

    The base filter limits the scan to rows that can fall into a bucket (pending and due
    within the next week, or completed today) so it uses ``followup_status_due_idx`` /
    ``followup_done_recent_idx`` instead of aggregating the whole history.
    """
    start = day_start(now)
    horizon = start + dt.timedelta(days=1 + UPCOMING_DAYS)
    relevant = Q(status=FollowUp.Status.PENDING, due_at__lt=horizon) | Q(
        status=FollowUp.Status.DONE, completed_at__gte=start
    )
    return qs.filter(relevant).aggregate(**{b: Count("id", filter=bucket_filter(b, now)) for b in BUCKETS})


def pending_for_lead(lead) -> FollowUp | None:
    return FollowUp.objects.filter(lead=lead, status=FollowUp.Status.PENDING).first()
