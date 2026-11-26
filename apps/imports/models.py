from django.conf import settings
from django.db import models
from django.db.models import Q


class ImportBatch(models.Model):
    """One uploaded CSV of enquiries: previewed first, then confirmed exactly once.

    ``rows`` holds the parsed, validated rows for the preview and is cleared after confirmation
    (the created customers/enquiries are the lasting record), so personal data is not kept twice.
    """

    class Status(models.TextChoices):
        PREVIEW = "preview", "Waiting for review"
        CONFIRMED = "confirmed", "Imported"
        DISCARDED = "discarded", "Discarded"

    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    pipeline = models.ForeignKey("leads.Pipeline", on_delete=models.PROTECT, related_name="+")
    file_name = models.CharField(max_length=200)
    file_sha256 = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PREVIEW)
    rows = models.JSONField(default=list, blank=True)
    total_rows = models.PositiveIntegerField(default=0)
    valid_rows = models.PositiveIntegerField(default=0)
    result = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # The same file content can be imported only once, even by two batches confirmed at once.
            models.UniqueConstraint(
                fields=["file_sha256"], condition=Q(status="confirmed"), name="import_file_confirmed_once"
            ),
        ]

    def __str__(self) -> str:
        return f"Import #{self.pk} · {self.file_name} · {self.get_status_display()}"
