"""Periodic first-response SLA and internal lead workflow processing."""

from datetime import timedelta

from django.db import transaction
from django.db.models import DateTimeField, Exists, ExpressionWrapper, F, OuterRef, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.permissions import visible_branches
from apps.audit.services import record_event
from apps.followups.models import Channel
from apps.followups.services import schedule_in_transaction
from apps.integrations.models import Communication, Conversation, InboundEvent
from apps.integrations.services import _fake_request, automatic_staff
from apps.leads.models import Lead
from apps.leads.services import reassign_lead

from .models import Attribution, Escalation, WorkflowPolicy
from .services import _human_contact, attribute_event, refresh_score


def capture_history(lead):
    if Attribution.objects.filter(lead=lead).exists():
        return
    events = (
        InboundEvent.objects.filter(
            status=InboundEvent.Status.PROCESSED,
            lead=lead,
            intake_branch_id=lead.branch_id,
        )
        .exclude(attribution={})
        .order_by("received_at", "id")
    )
    for event in events.iterator():
        if attribute_event(lead, event):
            break


def _repair_assignment(lead, policy):
    if visible_branches(lead.assigned_to).filter(pk=lead.branch_id).exists():
        return lead
    eligible = automatic_staff(lead.branch)
    if not eligible:
        return None
    index = policy.assignment_cursor % len(eligible)
    assignee = User.objects.get(pk=eligible[index])
    policy.assignment_cursor = (index + 1) % len(eligible)
    policy.save(update_fields=["assignment_cursor"])
    old_assignee = lead.assigned_to_id
    lead = reassign_lead(None, Lead.objects.all(), lead.pk, branch=lead.branch, assigned_to=assignee)
    thread = Conversation.objects.select_for_update().filter(lead=lead, assigned_to_id=old_assignee).first()
    if thread:
        thread.assigned_to = assignee
        thread.save(update_fields=["assigned_to"])
        record_event(
            None,
            "communications.assigned",
            target=thread,
            branch=lead.branch,
            changes={"assigned_to": [old_assignee, assignee.pk]},
        )
    record_event(
        None,
        "marketing.assigned",
        target=lead,
        branch=lead.branch,
        changes={"assigned_to": [old_assignee, assignee.pk]},
    )
    return lead


def _first_contact_at(lead, now):
    activity_at = (
        _human_contact(lead)
        .filter(created_at__lte=now)
        .order_by("created_at")
        .values_list(
            "created_at",
            flat=True,
        )
        .first()
    )
    sent_at = (
        Communication.objects.filter(
            conversation__lead=lead,
            direction=Communication.Direction.OUTBOUND,
            actor__isnull=False,
            sent_at__lte=now,
        )
        .order_by("sent_at")
        .values_list("sent_at", flat=True)
        .first()
    )
    return min((value for value in (activity_at, sent_at) if value is not None), default=None)


def _resolve(escalations, now, reason):
    for item in escalations:
        item.resolved_at = now
        item.save(update_fields=["resolved_at"])
        record_event(None, "marketing.sla_resolved", target=item, branch=item.branch, changes={"reason": reason})


def _create_escalation(lead, deadline, now):
    active_staff = User.objects.filter(is_active=True).order_by("pk")
    managers = active_staff.filter(role=User.Role.MANAGER, branches=lead.branch)
    owners = active_staff.filter(role=User.Role.OWNER)
    recipient = managers.first() or owners.first()
    if recipient is None:
        return None
    escalation, created = Escalation.objects.get_or_create(
        lead=lead,
        branch=lead.branch,
        defaults={"deadline": deadline, "recipient": recipient, "opened_at": now},
    )
    if created:
        record_event(
            None,
            "marketing.sla_escalated",
            target=escalation,
            branch=lead.branch,
            changes={"lead_id": lead.pk, "recipient_id": recipient.pk, "deadline": deadline.isoformat()},
        )
    elif escalation.resolved_at is None:
        previous = escalation.recipient_id
        eligible = active_staff.filter(Q(role=User.Role.OWNER) | Q(role=User.Role.MANAGER, branches=lead.branch))
        if not eligible.filter(pk=previous).exists():
            escalation.recipient = recipient
            escalation.save(update_fields=["recipient"])
            record_event(
                None,
                "marketing.sla_rerouted",
                target=escalation,
                branch=lead.branch,
                changes={"recipient_id": [previous, recipient.pk]},
            )


@transaction.atomic
def evaluate(lead_id, *, now=None):
    now = now or timezone.now()
    lead = (
        Lead.objects.select_for_update(of=("self",))
        .select_related("branch", "customer", "assigned_to")
        .filter(
            pk=lead_id,
        )
        .first()
    )
    if not lead:
        return
    capture_history(lead)
    refresh_score(lead, now=now)
    active = Escalation.objects.filter(lead=lead, resolved_at__isnull=True)
    policy = WorkflowPolicy.objects.select_for_update().filter(branch=lead.branch, enabled=True).first()
    if not lead.is_open or not lead.branch.is_active or not policy:
        _resolve(active, now, "Enquiry closed or automation inactive")
        return
    _resolve(active.exclude(branch=lead.branch), now, "Enquiry moved to another branch")
    routed = _repair_assignment(lead, policy)
    contact = _first_contact_at(lead, now)
    deadline = lead.created_at + timedelta(minutes=policy.first_response_minutes)
    if not contact and routed and not lead.followups.exists():
        channel = Channel.CALL if lead.customer.phone else Channel.EMAIL if lead.customer.email else Channel.OTHER
        followup = schedule_in_transaction(
            _fake_request(routed.assigned_to),
            routed,
            due_at=deadline,
            channel=channel,
            purpose="First enquiry response",
        )
        record_event(
            None,
            "marketing.followup_scheduled",
            target=followup,
            branch=lead.branch,
            changes={"lead_id": lead.pk, "assignee_id": routed.assigned_to_id},
        )
    if now >= deadline and (contact is None or contact > deadline):
        _create_escalation(lead, deadline, now)
    if contact is not None:
        _resolve(active, now, "Staff response recorded")


def run(limit=50):
    if limit <= 0:
        return 0
    now = timezone.now()
    open_escalations = Escalation.objects.filter(lead=OuterRef("pk"), resolved_at__isnull=True)
    sla_due = ExpressionWrapper(
        F("created_at") + timedelta(minutes=1) * F("branch__marketing_policy__first_response_minutes"),
        output_field=DateTimeField(),
    )
    due = (
        Lead.objects.filter(
            status=Lead.Status.OPEN,
            branch__is_active=True,
            branch__marketing_policy__enabled=True,
        )
        .alias(sla_due=sla_due)
        .filter(sla_due__lte=now)
        .filter(
            Q(marketing_score__evaluated_at__isnull=True) | Q(marketing_score__evaluated_at__lt=F("sla_due")),
        )
        .order_by("sla_due", "pk")
    )
    ids = list(due.values_list("pk", flat=True)[:limit])
    candidates = (
        Lead.objects.filter(
            Q(marketing_score__isnull=True)
            | Q(updated_at__gt=F("marketing_score__evaluated_at"))
            | Q(status=Lead.Status.OPEN, branch__marketing_policy__enabled=True)
            | Exists(open_escalations)
        )
        .exclude(pk__in=ids)
        .order_by(Coalesce("marketing_score__evaluated_at", "created_at"), "pk")
    )
    ids.extend(candidates.values_list("pk", flat=True)[: limit - len(ids)])
    for lead_id in ids:
        evaluate(lead_id)
    return len(ids)
