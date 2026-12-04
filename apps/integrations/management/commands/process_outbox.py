"""Deliver queued outbound work and process pending inbound enquiries.

    python manage.py process_outbox

Run this periodically (a systemd timer, like the existing maintenance jobs — see
docs/installation.md) rather than from a request: nothing in this project sends anything
synchronously, so the CRM stays fully usable while every provider is unreachable, and a crashed
or restarted server simply picks the same queue back up.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.audit.services import record_event
from apps.integrations.adapters import ADAPTERS, NeedsAttention, NotConfigured
from apps.integrations.communications import REPLY_KIND, check_approved_reply, record_reply_failure, record_sent
from apps.integrations.inbound import LEAD_PROVIDERS, process_event
from apps.integrations.models import AccountingExport, InboundEvent, OutboundTask
from apps.integrations.services import claim_due_tasks
from apps.marketing.workflows import run as run_marketing_workflows


class Command(BaseCommand):
    help = "Attempt delivery of queued outbound tasks and recover pending inbound enquiries."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **opts):
        from django.db import transaction
        from django.utils import timezone

        with transaction.atomic():
            stale = OutboundTask.objects.select_for_update().filter(
                status=OutboundTask.Status.SYNCING,
                updated_at__lt=timezone.now() - timezone.timedelta(minutes=15),
            )
            for task in stale.filter(kind=REPLY_KIND):
                self._hold_reply(task, "Send was interrupted. Check the provider before replying again.")
            stale.exclude(kind=REPLY_KIND).update(
                status=OutboundTask.Status.QUEUED,
                last_error="Recovered after the outbox worker stopped during delivery.",
                next_attempt_at=timezone.now(),
            )
        attempted = sent = failed = unconfigured = 0
        for task in claim_due_tasks(opts["limit"]):
            claimed_at = timezone.now()
            if not OutboundTask.objects.filter(
                pk=task.pk, status=OutboundTask.Status.QUEUED, next_attempt_at__lte=claimed_at
            ).update(status=OutboundTask.Status.SYNCING, updated_at=claimed_at):
                continue
            task.status = OutboundTask.Status.SYNCING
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
            try:
                if task.kind == REPLY_KIND:
                    check_approved_reply(task)
                outcome = adapter(task)
            except NotConfigured as exc:
                # A human needs to set up credentials; retrying on a timer would not help.
                if task.kind == REPLY_KIND:
                    self._hold_reply(task, str(exc))
                else:
                    task.status = OutboundTask.Status.NEEDS_ATTENTION
                    task.last_error = str(exc)
                    task.save(update_fields=["status", "last_error", "updated_at"])
                unconfigured += 1
            except NeedsAttention as exc:
                if task.kind == REPLY_KIND:
                    self._hold_reply(task, str(exc))
                else:
                    task.status = OutboundTask.Status.NEEDS_ATTENTION
                    task.last_error = str(exc)[:4000]
                    task.save(update_fields=["status", "last_error", "updated_at"])
                unconfigured += 1
            except Exception as exc:  # noqa: BLE001 - any adapter failure is a retryable delivery failure
                if task.kind == REPLY_KIND:
                    self._hold_reply(task, "Delivery is unconfirmed. Check the provider before replying again.")
                else:
                    task.mark_failed(
                        "Accounting export could not be checked. Retry or review provider configuration."
                        if task.provider in {"tally", "zoho_books"}
                        else str(exc)
                    )
                failed += 1
            else:
                # An adapter returns either a bare reference id, or (reference, extra result data).
                reference, result = outcome if isinstance(outcome, tuple) else (outcome, None)
                with transaction.atomic():
                    task.mark_sent(reference or "", result)
                    if task.provider in {"email", "whatsapp"}:
                        record_sent(task)
                    if task.provider in {"tally", "zoho_books"}:
                        export = AccountingExport.objects.select_related("invoice__lead__branch").get(task=task)
                        action = (
                            "accounting.tally_prepared" if task.provider == "tally" else "accounting.zoho_reconciled"
                        )
                        record_event(None, action, target=export, branch=export.invoice.lead.branch)
                sent += 1
        self.stdout.write(
            f"Attempted {attempted}: {sent} sent, {failed} failed/retrying, {unconfigured} needs attention."
        )
        received = (
            InboundEvent.objects.filter(provider__in=LEAD_PROVIDERS, status=InboundEvent.Status.RECEIVED)
            .order_by("id")
            .values_list("pk", flat=True)[: opts["limit"]]
        )
        for event_id in list(received):
            process_event(event_id)
        run_marketing_workflows(opts["limit"])

    @staticmethod
    def _hold_reply(task, error):
        from django.db import transaction

        with transaction.atomic():
            task.status = OutboundTask.Status.NEEDS_ATTENTION
            task.last_error = error
            task.save(update_fields=["status", "last_error", "updated_at"])
            record_reply_failure(task)
