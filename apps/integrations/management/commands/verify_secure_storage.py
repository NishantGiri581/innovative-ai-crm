"""Authenticate encrypted queue and document data without exposing plaintext."""

from cryptography.fernet import InvalidToken
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.integrations.communication_files import AttachmentUnavailable, attachment_cipher
from apps.integrations.models import CommunicationAttachment, InboundEvent, OutboundTask
from apps.integrations.queue_crypto import QueueDataUnavailable
from apps.travel.models import CustomerTravelDocument, TravelInsurance, VisaApplication
from apps.travel.tracking_security import TravelDataUnavailable, travel_cipher


class Command(BaseCommand):
    help = "Authenticate encrypted inbox, outbox and private document records."

    def add_arguments(self, parser):
        parser.add_argument("--rewrap-queues", action="store_true", help="Rewrite queue bodies using the first key.")

    def handle(self, *args, **options):
        try:
            inbound = self._queues(InboundEvent, ("payload",), options["rewrap_queues"])
            outbound = self._queues(OutboundTask, ("payload", "result"), options["rewrap_queues"])
            protected = sum(
                self._verify_fields(model, fields, travel_cipher)
                for model, fields in (
                    (VisaApplication, ("passport_ciphertext",)),
                    (TravelInsurance, ("policy_ciphertext",)),
                    (CustomerTravelDocument, ("reference_ciphertext", "file_ciphertext")),
                )
            )
            attachments = self._verify_fields(CommunicationAttachment, ("ciphertext",), attachment_cipher)
        except (InvalidToken, QueueDataUnavailable, AttachmentUnavailable, TravelDataUnavailable):
            raise CommandError("Unable to authenticate an encrypted record. Check the configured keys.") from None
        self.stdout.write(
            f"Authenticated {inbound} inbound, {outbound} outbound and {protected + attachments} files or identifiers."
        )

    @staticmethod
    def _queues(model, fields, rewrap):
        if not rewrap:
            return sum(1 for _ in model.objects.values_list(*fields).iterator())
        total = 0
        for pk in model.objects.order_by("pk").values_list("pk", flat=True).iterator():
            with transaction.atomic():
                records = model.objects.filter(pk=pk)
                values = records.select_for_update().values(*fields).first()
                if values is not None:
                    records.update(**values)
                    total += 1
        return total

    @staticmethod
    def _verify_fields(model, fields, get_cipher):
        cipher = None
        total = 0
        for row in model.objects.values_list(*fields).iterator():
            for value in row:
                if value:
                    cipher = cipher or get_cipher()
                    cipher.decrypt(bytes(value))
                    total += 1
        return total
