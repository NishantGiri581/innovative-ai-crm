"""Deals (won enquiries), manual payment entries and the lost reasons.

Money is always ``DecimalField(max_digits=12, decimal_places=2)``. Pending balance is never
stored: it is ``deal.amount - sum(non-void payments)``, computed from the saved entries.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q


class LostReason(models.TextChoices):
    PRICE = "price", "Price too high"
    COMPETITOR = "competitor", "Bought elsewhere"
    NOT_INTERESTED = "not_interested", "No longer interested"
    NO_RESPONSE = "no_response", "No response"
    NOT_AVAILABLE = "not_available", "Product / package not available"
    POSTPONED = "postponed", "Postponed plan"
    OTHER = "other", "Other"


class Deal(models.Model):
    """A won enquiry. Exactly one per enquiry (OneToOne = DB unique constraint)."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CANCELLED = "cancelled", "Cancelled"

    lead = models.OneToOneField("leads.Lead", on_delete=models.PROTECT, related_name="deal")
    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="deals")
    # Credited branch/staff at the time of the win (used by reports; not changed by later reassignment).
    branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, related_name="deals")
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="deals")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="INR")
    won_on = models.DateField()
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)

    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    cancel_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-won_on", "-id"]
        indexes = [
            models.Index(fields=["status", "won_on"], name="deal_status_won_idx"),
            models.Index(fields=["branch", "won_on"], name="deal_branch_won_idx"),
            models.Index(fields=["assigned_to", "won_on"], name="deal_assignee_won_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="deal_amount_gt_0"),
            models.CheckConstraint(
                condition=Q(status="active", cancelled_at__isnull=True)
                | Q(status="cancelled", cancelled_at__isnull=False),
                name="deal_cancel_consistent",
            ),
        ]

    def __str__(self) -> str:
        return f"Deal #{self.pk} · {self.customer} · {self.currency} {self.amount}"

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE


class Payment(models.Model):
    """A manually recorded payment received against a deal. Never deleted: wrong entries are voided."""

    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        UPI = "upi", "UPI"
        BANK = "bank", "Bank transfer"
        CARD = "card", "Card (at counter)"
        CHEQUE = "cheque", "Cheque"
        OTHER = "other", "Other"

    deal = models.ForeignKey(Deal, on_delete=models.PROTECT, related_name="payments")
    received_on = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField(max_length=10, choices=Method.choices, default=Method.UPI)
    reference = models.CharField(max_length=60, blank=True, help_text="Receipt no., UPI ref, cheque no. (optional)")
    note = models.CharField(max_length=200, blank=True)

    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    creation_token = models.UUIDField(null=True, blank=True, unique=True, editable=False)

    is_void = models.BooleanField(default=False)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    void_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["received_on", "id"]
        indexes = [models.Index(fields=["deal", "is_void"], name="payment_deal_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_gt_0"),
            models.CheckConstraint(
                condition=Q(is_void=False, voided_at__isnull=True) | Q(is_void=True, voided_at__isnull=False),
                name="payment_void_consistent",
            ),
        ]

    def __str__(self) -> str:
        return f"Payment #{self.pk} · {self.amount} on {self.received_on}"
