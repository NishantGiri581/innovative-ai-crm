"""Deliver queued outbound work (WhatsApp messages, emails, calendar syncs, ...).

    python manage.py process_outbox

Run this periodically (a systemd timer, like the existing maintenance jobs — see
docs/installation.md) rather than from a request: nothing in this project sends anything
synchronously, so the CRM stays fully usable while every provider is unreachable, and a crashed
or restarted server simply picks the same queue back up.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.integrations.adapters import ADAPTERS, NeedsAttention, NotConfigured
from apps.integrations.models import OutboundTask
from apps.integrations.services import claim_due_tasks


class Command(BaseCommand):
    help = "Attempt delivery of queued outbound integration tasks."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **opts):
        from django.db import transaction
        from django.utils import timezone

        with transaction.atomic():
            OutboundTask.objects.select_for_update().filter(
                status=OutboundTask.Status.SYNCING,
                updated_at__lt=timezone.now() - timezone.timedelta(minutes=15),
            ).update(
                status=OutboundTask.Status.QUEUED,
                last_error="Recovered after the outbox worker stopped during delivery.",
                next_attempt_at=timezone.now(),
            )
        attempted = sent = failed = unconfigured = 0
        for task in claim_due_tasks(opts["limit"]):
            attempted += 1
            adapter = ADAPTERS.get(task.provider)
            if adapter is None:
                task.status = OutboundTask.Status.NEEDS_ATTENTION
                task.last_error = (
                    f"No adapter configured for {task.get_provider_display()}. "
                    "See docs/installation.md to set up credentials for this integration."
                )
                task.save(update_fields=["status", "last_error", "updated_at"])
                unconfigured += 1
                continue
            task.status = OutboundTask.Status.SYNCING
            task.save(update_fields=["status", "updated_at"])
            try:
                outcome = adapter(task)
            except NotConfigured as exc:
                # A human needs to set up credentials; retrying on a timer would not help.
                task.status = OutboundTask.Status.NEEDS_ATTENTION
                task.last_error = str(exc)
                task.save(update_fields=["status", "last_error", "updated_at"])
                unconfigured += 1
            except NeedsAttention as exc:
                task.status = OutboundTask.Status.NEEDS_ATTENTION
                task.last_error = str(exc)[:4000]
                task.save(update_fields=["status", "last_error", "updated_at"])
                unconfigured += 1
            except Exception as exc:  # noqa: BLE001 - any adapter failure is a retryable delivery failure
                task.mark_failed(str(exc))
                failed += 1
            else:
                # An adapter returns either a bare reference id, or (reference, extra result data).
                reference, result = outcome if isinstance(outcome, tuple) else (outcome, None)
                task.mark_sent(reference or "", result)
                sent += 1
        self.stdout.write(
            f"Attempted {attempted}: {sent} sent, {failed} failed/retrying, {unconfigured} needs attention "
            "(no adapter configured)."
        )
