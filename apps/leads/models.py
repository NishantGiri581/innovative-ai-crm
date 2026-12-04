from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from . import presets


class Pipeline(models.Model):
    """A sales process with ordered stages. One per enabled industry preset (plus custom ones)."""

    class Preset(models.TextChoices):
        TRAVEL = "travel", "Tour & travel"
        CUSTOM = "custom", "Custom"

    name = models.CharField(max_length=80)
    preset = models.CharField(max_length=20, choices=Preset.choices, default=Preset.CUSTOM)
    is_active = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False, help_text="Used for new enquiries unless another is chosen.")
    legacy_preset = models.CharField(max_length=20, blank=True, default="")
    legacy_is_active = models.BooleanField(null=True, blank=True)
    legacy_is_default = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_default", "name"]
        constraints = [
            models.UniqueConstraint(fields=["preset"], condition=~Q(preset="custom"), name="pipeline_one_per_preset"),
            models.UniqueConstraint(
                fields=["is_default"], condition=Q(is_default=True), name="pipeline_single_default"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def is_travel(self) -> bool:
        return self.preset == self.Preset.TRAVEL


class Stage(models.Model):
    class Kind(models.TextChoices):
        OPEN = presets.OPEN, "Open"
        WON = presets.WON, "Won"
        LOST = presets.LOST, "Lost"

    pipeline = models.ForeignKey(Pipeline, on_delete=models.PROTECT, related_name="stages")
    key = models.SlugField(max_length=40, help_text="Stable identifier used by the application.")
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OPEN)
    position = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["pipeline", "position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["pipeline", "key"], name="stage_key_unique_per_pipeline"),
        ]

    def __str__(self) -> str:
        return self.name


class Lead(models.Model):
    """An enquiry from a customer. A customer can have many leads."""

    class Status(models.TextChoices):
        OPEN = presets.OPEN, "Open"
        WON = presets.WON, "Won"
        LOST = presets.LOST, "Lost"

    class Source(models.TextChoices):
        WALK_IN = "walk_in", "Walk-in"
        PHONE = "phone", "Phone call"
        WHATSAPP = "whatsapp", "WhatsApp"
        WEBSITE = "website", "Website"
        EMAIL = "email", "Email"
        TELEGRAM = "telegram", "Telegram"
        GOOGLE = "google", "Google"
        REFERRAL = "referral", "Referral"
        SOCIAL = "social", "Social media"
        CSV_IMPORT = "csv_import", "CSV import"
        OTHER = "other", "Other"

    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="leads")
    pipeline = models.ForeignKey(Pipeline, on_delete=models.PROTECT, related_name="leads")
    stage = models.ForeignKey(Stage, on_delete=models.PROTECT, related_name="leads")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, related_name="leads")
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="assigned_leads")
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.WALK_IN)
    requirement = models.CharField("looking for", max_length=200, blank=True)
    expected_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_activity_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    creation_token = models.UUIDField(null=True, blank=True, unique=True, editable=False)

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [
            models.Index(fields=["status", "-updated_at", "-id"], name="lead_status_recent_idx"),
            models.Index(fields=["branch", "status", "-updated_at"], name="lead_branch_status_idx"),
            models.Index(fields=["assigned_to", "status", "-updated_at"], name="lead_assignee_status_idx"),
            models.Index(fields=["stage", "-updated_at"], name="lead_stage_recent_idx"),
            models.Index(fields=["customer", "-created_at"], name="lead_customer_idx"),
            models.Index(fields=["status", "last_activity_at"], name="lead_status_activity_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(expected_value__isnull=True) | Q(expected_value__gte=0), name="lead_expected_value_gte_0"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.customer.name} — {self.requirement or self.pipeline.name}"

    @property
    def is_open(self) -> bool:
        return self.status == self.Status.OPEN


class Activity(models.Model):
    """Timeline entry on a lead. System events and staff notes."""

    class Kind(models.TextChoices):
        CREATED = "created", "Enquiry created"
        NOTE = "note", "Note"
        STAGE = "stage", "Stage changed"
        ASSIGNED = "assigned", "Reassigned"
        EDITED = "edited", "Details edited"
        QUOTE = "quote", "Quote shared"
        CONTACT = "contact", "Customer contacted"
        FOLLOWUP_SET = "followup_set", "Follow-up scheduled"
        FOLLOWUP_CANCELLED = "followup_cancelled", "Follow-up cancelled"
        WON = "won", "Closed — won"
        LOST = "lost", "Closed — lost"
        REOPENED = "reopened", "Reopened"
        PAYMENT = "payment", "Payment recorded"
        PAYMENT_VOID = "payment_void", "Payment entry voided"
        BOOKING = "booking", "Booking updated"

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="activities")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    body = models.TextField(blank=True)
    data = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["lead", "-created_at"], name="activity_lead_recent_idx")]
        verbose_name_plural = "activities"

    def __str__(self) -> str:
        return f"{self.get_kind_display()} on lead #{self.lead_id}"
