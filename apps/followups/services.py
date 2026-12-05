"""Follow-up writes. Each runs in one transaction with the enquiry row locked."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.leads.models import Activity, Lead
from apps.leads.services import LeadActionError, _lock_open_lead, _touch

from .models import FollowUp

STALE_MESSAGE = (
    "This enquiry changed after you opened it (another action or a repeated click), so nothing was saved. "
    "Check the latest timeline and try again."
)


def _lock_lead(scoped_leads, lead_id) -> Lead:
    lead = scoped_leads.select_for_update().filter(pk=lead_id).first()
    if lead is None:
        raise LeadActionError("This enquiry is not available to you.")
    return lead


def check_version(lead, expected_version: str | None) -> None:
    """Refuse stale or repeated follow-up forms. ``expected_version`` is the enquiry's
    ``updated_at`` when the page was rendered; every follow-up action bumps it."""
    if expected_version and expected_version != lead.updated_at.isoformat():
        raise LeadActionError(STALE_MESSAGE)


def _pending(lead) -> FollowUp | None:
    return FollowUp.objects.select_for_update().filter(lead=lead, status=FollowUp.Status.PENDING).first()


def _create_pending(request, lead, *, due_at, channel, purpose="") -> FollowUp:
    followup = FollowUp.objects.create(
        lead=lead,
        branch_id=lead.branch_id,
        assigned_to_id=lead.assigned_to_id,
        due_at=due_at,
        channel=channel,
        purpose=purpose,
        created_by=request.user,
    )
    Activity.objects.create(
        lead=lead,
        kind=Activity.Kind.FOLLOWUP_SET,
        actor=request.user,
        body=purpose,
        data={"due": timezone.localtime(due_at).strftime("%d %b %Y %H:%M"), "channel": followup.get_channel_display()},
    )
    return followup


def schedule_in_transaction(request, lead, *, due_at, channel, purpose="") -> FollowUp:
    """Create or reschedule the single pending follow-up. Caller holds the lead row lock."""
    pending = _pending(lead)
    if pending is None:
        return _create_pending(request, lead, due_at=due_at, channel=channel, purpose=purpose)
    old_due = timezone.localtime(pending.due_at).strftime("%d %b %Y %H:%M")
    pending.due_at = due_at
    pending.channel = channel
    pending.purpose = purpose
    pending.save(update_fields=["due_at", "channel", "purpose"])
    Activity.objects.create(
        lead=lead,
        kind=Activity.Kind.FOLLOWUP_SET,
        actor=request.user,
        body=purpose,
        data={
            "due": timezone.localtime(due_at).strftime("%d %b %Y %H:%M"),
            "channel": pending.get_channel_display(),
            "rescheduled_from": old_due,
        },
    )
    return pending


def schedule_followup(
    request, scoped_leads, lead_id: int, *, due_at, channel, purpose="", expected_version=None
) -> FollowUp:
    with transaction.atomic():
        lead = _lock_open_lead(scoped_leads, lead_id)
        check_version(lead, expected_version)
        followup = schedule_in_transaction(request, lead, due_at=due_at, channel=channel, purpose=purpose)
        _touch(lead)
        lead.save(update_fields=["last_activity_at", "updated_at"])
    return followup


def record_contact(
    request,
    scoped_leads,
    lead_id: int,
    *,
    channel,
    outcome,
    notes="",
    next_due_at=None,
    next_channel="call",
    expected_pending: str | None = None,
    expected_version: str | None = None,
) -> FollowUp | None:
    """Log a call/visit/message. Completes the pending follow-up (if any) and optionally schedules the next one.

    ``expected_pending`` is the pending follow-up id the form was rendered with ("none" if none).
    If the current state differs, the form is a repeat or stale (double click, second tab) and
    nothing is saved — otherwise a double click would complete the follow-up the first click created.
    Returns the new pending follow-up, or None.
    """
    with transaction.atomic():
        lead = _lock_lead(scoped_leads, lead_id)
        check_version(lead, expected_version)
        if next_due_at and not lead.is_open:
            raise LeadActionError("This enquiry is closed; no new follow-up can be scheduled.")
        now = timezone.now()
        pending = _pending(lead)
        if expected_pending:
            current = str(pending.pk) if pending else "none"
            if expected_pending != current:
                raise LeadActionError(
                    "This contact was already saved, or the follow-up changed in the meantime. Check the timeline."
                )
        if pending is not None:
            pending.status = FollowUp.Status.DONE
            pending.completed_at = now
            pending.completed_by = request.user
            pending.outcome = outcome
            pending.notes = notes
            pending.save(update_fields=["status", "completed_at", "completed_by", "outcome", "notes"])
        activity = Activity(
            lead=lead,
            kind=Activity.Kind.CONTACT,
            actor=request.user,
            body=notes,
            data={"channel": channel, "outcome": outcome, "completed_followup": pending.pk if pending else None},
        )
        activity.save()
        new = None
        if next_due_at:
            new = _create_pending(request, lead, due_at=next_due_at, channel=next_channel)
        _touch(lead, now)
        lead.save(update_fields=["last_activity_at", "updated_at"])
    return new


def cancel_followup(request, scoped_leads, lead_id: int, reason: str = "", expected_version=None) -> None:
    with transaction.atomic():
        lead = _lock_lead(scoped_leads, lead_id)
        check_version(lead, expected_version)
        pending = _pending(lead)
        if pending is None:
            raise LeadActionError("There is no pending follow-up to cancel.")
        cancel_pending_in_transaction(request, lead, pending, reason)
        _touch(lead)
        lead.save(update_fields=["last_activity_at", "updated_at"])


def mark_done(request, scoped_leads, lead_id: int, followup_id: int, expected_version: str) -> None:
    """Complete exactly the displayed task without claiming that contact occurred."""
    with transaction.atomic():
        lead = _lock_lead(scoped_leads, lead_id)
        pending = _pending(lead)
        if not expected_version or pending is None or pending.pk != followup_id:
            raise LeadActionError(STALE_MESSAGE)
        check_version(lead, expected_version)
        now = timezone.now()
        pending.status = FollowUp.Status.DONE
        pending.completed_at = now
        pending.completed_by = request.user
        pending.save(update_fields=["status", "completed_at", "completed_by"])
        _touch(lead, now)
        lead.save(update_fields=["last_activity_at", "updated_at"])
        record_event(request, "followup.mark_done", target=pending, branch=lead.branch)


def cancel_pending_in_transaction(request, lead, pending=None, reason: str = "") -> None:
    """Also used when an enquiry is closed (phase 5). Caller holds the lead row lock."""
    pending = pending or _pending(lead)
    if pending is None:
        return
    pending.status = FollowUp.Status.CANCELLED
    pending.completed_at = timezone.now()
    pending.completed_by = request.user
    pending.notes = reason
    pending.save(update_fields=["status", "completed_at", "completed_by", "notes"])
    Activity.objects.create(lead=lead, kind=Activity.Kind.FOLLOWUP_CANCELLED, actor=request.user, body=reason)


def sync_pending_assignment(lead) -> None:
    """Move *all* of the enquiry's follow-ups (pending and history) to its current branch/assignee.

    Follow-up visibility is scoped on these mirrored columns, so leaving finished rows behind
    would keep showing the customer to the previous owner. Who did the work stays in
    ``completed_by``. Call inside the reassign transaction (lead row locked).
    """
    FollowUp.objects.filter(lead=lead).update(branch_id=lead.branch_id, assigned_to_id=lead.assigned_to_id)
