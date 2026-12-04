"""Durable queue observation, independent of payloads and provider credentials."""

from django.db.models import Count, Max, Min
from django.db.models.functions import Greatest
from django.utils import timezone

from .models import InboundEvent, OutboundTask, QueueCheckpoint, WebhookWindow

CHECKPOINT = "local-integrations"


def note_started():
    QueueCheckpoint.objects.get_or_create(name=CHECKPOINT)
    QueueCheckpoint.objects.filter(name=CHECKPOINT).update(last_started_at=Greatest("last_started_at", timezone.now()))


def note_completed():
    inbound = InboundEvent.objects.filter(status=InboundEvent.Status.PROCESSED).aggregate(pk=Max("pk"))["pk"] or 0
    outbound = OutboundTask.objects.filter(status=OutboundTask.Status.SENT).aggregate(pk=Max("pk"))["pk"] or 0
    QueueCheckpoint.objects.filter(name=CHECKPOINT).update(
        last_completed_at=Greatest("last_completed_at", timezone.now()),
        latest_processed_inbound_id=Greatest("latest_processed_inbound_id", inbound),
        latest_sent_outbound_id=Greatest("latest_sent_outbound_id", outbound),
    )
    WebhookWindow.objects.filter(window__lt=timezone.now() - timezone.timedelta(hours=1)).delete()


def health_snapshot():
    now = timezone.now()
    checkpoint = QueueCheckpoint.objects.filter(name=CHECKPOINT).first()
    oldest_inbound = InboundEvent.objects.filter(status=InboundEvent.Status.RECEIVED).aggregate(
        oldest=Min("received_at"),
    )["oldest"]
    oldest_outbound = OutboundTask.objects.filter(status=OutboundTask.Status.QUEUED).aggregate(
        oldest=Min("created_at"),
    )["oldest"]
    return {
        "checkpoint": checkpoint,
        "stale": not checkpoint
        or not checkpoint.last_completed_at
        or checkpoint.last_completed_at < now - timezone.timedelta(minutes=15),
        "oldest_inbound": oldest_inbound,
        "oldest_outbound": oldest_outbound,
        "inbound": InboundEvent.objects.order_by().values("provider", "status").annotate(count=Count("pk")),
        "outbound": OutboundTask.objects.order_by().values("provider", "status").annotate(count=Count("pk")),
    }
