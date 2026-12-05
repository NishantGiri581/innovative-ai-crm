from datetime import timedelta
from itertools import pairwise

from django.db.models import Count, F, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.followups.models import FollowUp
from apps.followups.selectors import day_start


def _sparkline(label, counts):
    scale = max(max(counts), 1)
    return {
        "label": label,
        "summary": ", ".join(str(count) for count in counts),
        "points": " ".join(f"{2 + index * 13},{22 - round(count * 18 / scale)}" for index, count in enumerate(counts)),
    }


def dashboard_trends(followups, enquiries):
    """Seven local calendar days of recorded events, oldest first."""
    now = timezone.now()
    starts = [day_start(now - timedelta(days=offset)) for offset in range(6, -2, -1)]
    active = Q(status__in=(FollowUp.Status.PENDING, FollowUp.Status.DONE))
    done = Q(status=FollowUp.Status.DONE)
    due_window = Q(due_at__gte=starts[0], due_at__lt=starts[-1])
    done_window = Q(completed_at__gte=starts[0], completed_at__lt=starts[-1])
    counts = {}
    for index, (start, end) in enumerate(pairwise(starts)):
        due = Q(due_at__gte=start, due_at__lt=end)
        completed = Q(completed_at__gte=start, completed_at__lt=end)
        counts[f"scheduled_{index}"] = Count("pk", filter=active & due)
        counts[f"done_{index}"] = Count("pk", filter=done & completed)
        counts[f"late_{index}"] = Count("pk", filter=done & completed & Q(due_at__date__lt=F("completed_at__date")))
    followup_counts = followups.filter((active & due_window) | (done & done_window)).aggregate(**counts)
    lead_counts = dict(
        enquiries.filter(created_at__gte=starts[0], created_at__lt=starts[-1])
        .values(day=TruncDate("created_at"))
        .annotate(count=Count("pk"))
        .order_by("day")
        .values_list("day", "count")
    )
    return {
        "late": _sparkline("Late completions", [followup_counts[f"late_{index}"] for index in range(7)]),
        "scheduled": _sparkline(
            "Follow-ups scheduled by due date", [followup_counts[f"scheduled_{index}"] for index in range(7)]
        ),
        "done": _sparkline("Follow-ups completed", [followup_counts[f"done_{index}"] for index in range(7)]),
        "new": _sparkline("New enquiries", [lead_counts.get(start.date(), 0) for start in starts[:-1]]),
    }
