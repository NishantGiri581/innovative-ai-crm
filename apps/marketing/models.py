from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Channel(models.TextChoices):
    EMAIL = "email", "Email"
    WHATSAPP = "whatsapp", "WhatsApp"


class Campaign(models.Model):
    branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, related_name="+")
    code = models.CharField(max_length=200, help_text="Match the inbound campaign ID or UTM campaign.")
    name = models.CharField(max_length=120)
    cost = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["branch", "code"], name="campaign_unique_branch_code"),
            models.CheckConstraint(condition=Q(cost__gte=0), name="campaign_nonnegative_cost"),
        ]

    def __str__(self):
        return self.name


class Attribution(models.Model):
    lead = models.OneToOneField("leads.Lead", on_delete=models.CASCADE, related_name="marketing_attribution")
    branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, related_name="+")
    campaign_code = models.CharField(max_length=200, blank=True)
    referral = models.CharField(max_length=200, blank=True)
    source = models.CharField(max_length=20)
    event = models.ForeignKey("integrations.InboundEvent", on_delete=models.SET_NULL, null=True, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["branch", "campaign_code"], name="marketing_attribution_idx")]

    def __str__(self):
        return f"Attribution for enquiry #{self.lead_id}"


class Suppression(models.Model):
    channel = models.CharField(max_length=10, choices=Channel.choices)
    address = models.CharField(max_length=254)
    blocked = models.BooleanField(default=False)
    blocked_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["channel", "address"], name="marketing_suppression_address")]

    def __str__(self):
        return f"Marketing suppression #{self.pk}"


class Consent(models.Model):
    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="+")
    channel = models.CharField(max_length=10, choices=Channel.choices)
    address = models.CharField(max_length=254)
    granted = models.BooleanField()
    evidence = models.CharField(max_length=300)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["customer", "channel", "address", "-id"], name="marketing_consent_latest")]

    def __str__(self):
        return f"Marketing consent decision #{self.pk}"


class LeadScore(models.Model):
    lead = models.OneToOneField("leads.Lead", on_delete=models.CASCADE, related_name="marketing_score")
    total = models.PositiveSmallIntegerField()
    breakdown = models.JSONField()
    rule_version = models.PositiveSmallIntegerField()
    evaluated_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(total__lte=100), name="marketing_score_at_most_100")]

    def __str__(self):
        return f"Score for enquiry #{self.lead_id}"


class WorkflowPolicy(models.Model):
    branch = models.OneToOneField("organizations.Branch", on_delete=models.CASCADE, related_name="marketing_policy")
    enabled = models.BooleanField(default=False)
    first_response_minutes = models.PositiveSmallIntegerField(
        default=120,
        validators=[MinValueValidator(5), MaxValueValidator(2880)],
    )
    assignment_cursor = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(first_response_minutes__gte=5, first_response_minutes__lte=2880),
                name="marketing_sla_minutes_range",
            )
        ]

    def __str__(self):
        return f"Workflow policy for branch #{self.branch_id}"


class Escalation(models.Model):
    lead = models.ForeignKey("leads.Lead", on_delete=models.CASCADE, related_name="marketing_escalations")
    branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, related_name="+")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    deadline = models.DateTimeField()
    opened_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["lead", "branch"], name="marketing_sla_once_per_branch")]
        indexes = [models.Index(fields=["branch", "resolved_at", "deadline"], name="marketing_sla_open_idx")]

    def __str__(self):
        return f"SLA escalation #{self.pk}"


class CampaignDraft(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="drafts")
    text = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    approved_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(approved_by__isnull=True, approved_at__isnull=True)
                | Q(approved_by__isnull=False, approved_at__isnull=False),
                name="marketing_draft_approval_consistent",
            )
        ]

    def __str__(self):
        return f"Campaign draft #{self.pk}"
