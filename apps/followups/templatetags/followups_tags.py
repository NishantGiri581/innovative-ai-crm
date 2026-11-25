import datetime as dt

from django import template
from django.utils import timezone

from apps.followups.models import Channel, Outcome
from apps.followups.selectors import day_start

register = template.Library()


@register.filter
def due_label(value):
    """'Overdue · 2 days', 'Today 11:00', 'Tomorrow 10:30', or '28 Nov 15:00'."""
    if not value:
        return ""
    local = timezone.localtime(value)
    start = day_start()
    if local < start:
        days = (start.date() - local.date()).days
        return f"Overdue · {days} day{'s' if days != 1 else ''}"
    if local < start + dt.timedelta(days=1):
        return f"Today {local:%H:%M}"
    if local < start + dt.timedelta(days=2):
        return f"Tomorrow {local:%H:%M}"
    return local.strftime("%d %b %H:%M")


@register.filter
def due_class(value):
    if not value:
        return ""
    local = timezone.localtime(value)
    start = day_start()
    if local < start:
        return "due-overdue"
    if local < start + dt.timedelta(days=1):
        return "due-today"
    return "due-later"


@register.filter
def outcome_label(value):
    try:
        return Outcome(value).label
    except ValueError:
        return value


@register.filter
def channel_label(value):
    try:
        return Channel(value).label
    except ValueError:
        return value
