"""Auto-sync pending follow-ups to Google Calendar through a signal, not a direct call from
``apps.followups`` — that app has no idea this one exists, and keeps working exactly as before
(and fully offline) whether or not Google Calendar is turned on. Connected in ``IntegrationsConfig.ready()``.
"""

from __future__ import annotations

import datetime as dt

from django.db.models.signals import post_save

from . import services
from .models import IntegrationSettings

DEFAULT_EVENT_MINUTES = 30


def connect():
    from apps.followups.models import FollowUp

    post_save.connect(_on_followup_saved, sender=FollowUp, dispatch_uid="integrations_followup_calendar_sync")


def _on_followup_saved(sender, instance, **kwargs):
    if not IntegrationSettings.current().google_calendar_enabled:
        return
    followup = instance
    if followup.status != "pending":
        services.enqueue_calendar_delete(followup)
        return
    start = followup.due_at
    end = start + dt.timedelta(minutes=DEFAULT_EVENT_MINUTES)
    services.enqueue_calendar_sync(
        followup,
        summary=f"Follow up: {followup.lead.customer.name}",
        start=start,
        end=end,
        description=(followup.purpose or "") + f"\n\nEnquiry: {followup.lead.requirement}",
        # FollowUp has no updated_at; a new sync is wanted exactly when due_at changes
        # (a reschedule) — status is already handled by the early return above.
        version=start.isoformat(),
    )
