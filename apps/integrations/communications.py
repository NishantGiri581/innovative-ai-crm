"""Conversation history and approved replies over the existing durable integrations."""

from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.db.models import Exists, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.accounts.permissions import is_sales, scope_records, visible_branches
from apps.audit.services import record_event

from .adapters import NeedsAttention
from .models import Communication, Conversation, ConversationRead, InboundEvent, OutboundTask, Provider

REPLY_KIND = "inbox_reply"
REPLY_CHANNELS = {Provider.EMAIL, Provider.WHATSAPP}
RECEIPT_STATES = {"sent": 1, "failed": 2, "delivered": 3, "read": 4}
QUICK_REPLIES = {
    "acknowledge": "Thanks for reaching out. We’ve received your message and will follow up with you.",
    "details": "Could you share your preferred travel dates and the number of travellers?",
    "checking": "I’ll check the details and get back to you once they are confirmed.",
    "quote": "I’ve shared your travel quote. Would you like me to walk you through the itinerary or pricing?",
    "documents": "Your trip is coming up. Please let us know if you need help with any pending travel documents.",
    "payment": (
        "A quick reminder about the balance for your upcoming trip. Let us know if you need the payment details again."
    ),
}


def conversations_for(user):
    visible = scope_records(user, Conversation.objects.all(), branch_field="lead__branch")
    if is_sales(user):
        visible = visible.filter(lead__branch__in=visible_branches(user))
    return visible


def with_unread(conversations, user):
    read_through = ConversationRead.objects.filter(conversation=OuterRef("pk"), user=user).values("through")
    return conversations.annotate(
        read_position=Coalesce(Subquery(read_through), 0, output_field=ConversationRead._meta.get_field("through")),
    ).annotate(
        unread=Exists(
            Communication.objects.filter(
                conversation=OuterRef("pk"),
                direction=Communication.Direction.INBOUND,
                pk__gt=OuterRef("read_position"),
            )
        )
    )


def _conversation_for_lead(lead):
    return Conversation.objects.get_or_create(lead=lead, defaults={"assigned_to_id": lead.assigned_to_id})[0]


def touch(conversation):
    Conversation.objects.filter(pk=conversation.pk).update(last_activity_at=timezone.now())


def _provider_time(value, received_at):
    try:
        timestamp = datetime.fromtimestamp(int(value), tz=UTC)
    except (TypeError, ValueError, OSError, OverflowError):
        return None
    if timestamp <= received_at + timedelta(minutes=5):
        return min(timestamp, received_at)
    return None


def record_received(event, lead, data):
    conversation = _conversation_for_lead(lead)
    body = data.get("message", "")
    address = ""
    until = None
    account = ""
    occurred = event.received_at
    if event.provider == Provider.WHATSAPP:
        body = event.payload.get("text", "")
        if not body and event.payload.get("type") not in (None, "text"):
            body = "WhatsApp media message. Open the provider inbox to review the original."
        source_time = _provider_time(event.payload.get("timestamp"), event.received_at)
        account = event.payload.get("account") or ""
        if source_time and account:
            occurred = source_time
            until = source_time + timedelta(hours=24)
            address = data["phone"].lstrip("+")
    elif event.provider == Provider.EMAIL:
        address = data["email"].lower() if len(data["email"]) <= 254 else ""
    message, created = Communication.objects.get_or_create(
        inbound_event=event,
        defaults={
            "conversation": conversation,
            "direction": Communication.Direction.INBOUND,
            "provider": event.provider,
            "body": body,
            "reply_address": address,
            "reply_until": until,
            "provider_account": account,
            "received_at": event.received_at,
            "occurred_at": occurred,
        },
    )
    if created:
        touch(conversation)
        record_event(None, "communications.received", target=message, branch=lead.branch)


def record_queued(lead, task, *, actor=None, reply_to=None):
    conversation = _conversation_for_lead(lead)
    message, created = Communication.objects.get_or_create(
        outbox_task=task,
        defaults={
            "conversation": conversation,
            "direction": Communication.Direction.OUTBOUND,
            "provider": task.provider,
            "body": task.payload.get("body") or task.payload.get("text", ""),
            "actor": actor,
            "reply_to": reply_to,
            "occurred_at": task.created_at,
        },
    )
    if created:
        touch(conversation)
        if task.kind != REPLY_KIND:
            record_event(None, "communications.queued", target=message, branch=lead.branch, actor=actor)
    return message


def sync_lead_assignment(request, lead, old_branch_id):
    if old_branch_id == lead.branch_id:
        return
    thread = Conversation.objects.select_for_update().filter(lead=lead).first()
    if thread and thread.assigned_to_id != lead.assigned_to_id:
        previous = thread.assigned_to_id
        thread.assigned_to_id = lead.assigned_to_id
        thread.save(update_fields=["assigned_to"])
        record_event(
            request,
            "communications.assigned",
            target=thread,
            branch=lead.branch,
            changes={"assigned_to": [previous, thread.assigned_to_id]},
        )


def reply_available(inbound):
    if not inbound or not inbound.reply_address:
        return False
    if inbound.provider == Provider.EMAIL:
        return all((settings.EMAIL_HOST, settings.EMAIL_HOST_USER, settings.EMAIL_HOST_PASSWORD))
    return (
        inbound.provider == Provider.WHATSAPP
        and bool(settings.WHATSAPP_ACCESS_TOKEN)
        and inbound.provider_account == settings.WHATSAPP_PHONE_NUMBER_ID
        and inbound.reply_until is not None
        and inbound.reply_until > timezone.now()
    )


def queue_reply(request, thread, inbound, body, token):
    from .services import enqueue_outbound

    lead = thread.lead
    key = f"communications:{thread.pk}:{token}"
    existing = OutboundTask.objects.filter(idempotency_key=key).first()
    if existing:
        return
    if not reply_available(inbound):
        raise ValueError("Replies are unavailable for this sender or the WhatsApp reply window has expired.")
    payload = (
        {"to": [inbound.reply_address], "subject": "Re: Your travel enquiry", "body": body}
        if inbound.provider == Provider.EMAIL
        else {"to": inbound.reply_address, "text": body}
    )
    payload["approved_branch_id"] = lead.branch_id
    payload["approved_customer_id"] = lead.customer_id
    task = enqueue_outbound(inbound.provider, REPLY_KIND, payload, idempotency_key=key, related=lead)
    message = record_queued(lead, task, actor=request.user, reply_to=inbound)
    record_event(request, "communications.reply_approved", target=message, branch=lead.branch)


def check_approved_reply(task):
    message = (
        Communication.objects.select_related("reply_to", "conversation__lead", "actor")
        .filter(
            outbox_task=task,
        )
        .first()
    )
    if (
        not message
        or not message.actor
        or not message.actor.is_active
        or not reply_available(message.reply_to)
        or message.conversation.lead.branch_id != task.payload.get("approved_branch_id")
        or message.conversation.lead.customer_id != task.payload.get("approved_customer_id")
        or not conversations_for(message.actor).filter(pk=message.conversation_id).exists()
    ):
        raise NeedsAttention("The approved reply no longer meets the inbox delivery requirements.")
    original = message.reply_to
    to = [original.reply_address] if original.provider == Provider.EMAIL else original.reply_address
    if (
        original.conversation_id != message.conversation_id
        or original.provider != task.provider
        or task.payload.get("to") != to
        or task.payload.get("body", task.payload.get("text")) != message.body
    ):
        raise NeedsAttention("The queued reply no longer matches the staff approval.")


def record_reply_failure(task):
    message = Communication.objects.select_related("conversation__lead").filter(outbox_task=task).first()
    if message:
        record_event(
            None, "communications.delivery_needs_attention", target=message, branch=message.conversation.lead.branch
        )


def _apply_receipt(message, event):
    status = event.payload.get("status")
    if status not in RECEIPT_STATES:
        return
    task = message.outbox_task
    recipient = task.payload.get("to")
    if recipient and event.payload.get("recipient") != recipient:
        return
    if RECEIPT_STATES[status] <= RECEIPT_STATES.get(message.delivery, 0):
        return
    message.delivery = status
    message.delivery_at = _provider_time(event.payload.get("timestamp"), event.received_at) or event.received_at
    message.save(update_fields=["delivery", "delivery_at"])
    record_event(
        None,
        "communications.delivery_updated",
        target=message,
        branch=message.conversation.lead.branch,
        changes={"delivery": status},
    )


def record_receipt(event):
    ref = event.payload.get("message_id")
    if not ref:
        return
    messages = (
        Communication.objects.select_for_update(of=("self",))
        .select_related("outbox_task")
        .filter(
            provider=Provider.WHATSAPP,
            outbox_task__provider_reference=ref,
        )
    )
    for message in messages:
        _apply_receipt(message, event)


def record_sent(task):
    message = Communication.objects.select_for_update().filter(outbox_task=task).first()
    if message is None:
        return
    message.sent_at = task.updated_at
    message.delivery = Communication.Delivery.SENT
    message.delivery_at = task.updated_at
    message.save(update_fields=["sent_at", "delivery", "delivery_at"])
    record_event(None, "communications.sent", target=message, branch=message.conversation.lead.branch)
    if task.provider == Provider.WHATSAPP and task.provider_reference:
        # A signed receipt can race the worker response and arrive before its reference is stored.
        for event in InboundEvent.objects.filter(
            provider=Provider.WHATSAPP,
            external_event_id__in=[f"status:{task.provider_reference}:{state}" for state in RECEIPT_STATES],
        ).order_by("received_at", "id"):
            _apply_receipt(message, event)


def suggest_reply(body):
    """Local rule-based assistant. Suggestions contain no promises, quotes or provider claims."""
    words = body.casefold()
    if any(word in words for word in ("book", "available", "availability", "confirm")):
        return QUICK_REPLIES["checking"]
    if any(word in words for word in ("tour", "trip", "price", "package")):
        return QUICK_REPLIES["details"]
    return QUICK_REPLIES["acknowledge"]
