from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models
from django.db.models import Q
from django.db.models.functions import Upper


class CustomerQuerySet(models.QuerySet):
    def active(self):
        """Customers that have not been merged into another record."""
        return self.filter(merged_into__isnull=True)


class Customer(models.Model):
    """A person or company. One customer can have many enquiries (leads).

    ``branch`` is the home branch; ``assigned_to`` is the staff member who owns
    the relationship. Both drive permission scoping (see accounts.permissions).
    """

    branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, related_name="customers")
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="assigned_customers"
    )
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=16, help_text="Normalized, e.g. +919876543210.")
    alt_phone = models.CharField("alternate phone", max_length=16, blank=True)
    email = models.EmailField(blank=True)
    city = models.CharField(max_length=80, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    merged_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="merged_from")
    merged_at = models.DateTimeField(null=True, blank=True)

    # One-time token from the create form; makes double-submits idempotent.
    creation_token = models.UUIDField(null=True, blank=True, unique=True, editable=False)

    objects = CustomerQuerySet.as_manager()

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [
            models.Index(fields=["-updated_at", "-id"], name="customer_recent_idx"),
            models.Index(fields=["phone"], name="customer_phone_idx"),
            models.Index(fields=["alt_phone"], name="customer_alt_phone_idx", condition=~Q(alt_phone="")),
            models.Index(fields=["branch", "-updated_at"], name="customer_branch_recent_idx"),
            models.Index(fields=["assigned_to", "-updated_at"], name="customer_assignee_recent_idx"),
            # Trigram indexes serve icontains (UPPER(col) LIKE UPPER('%q%')) and partial phone search.
            GinIndex(OpClass(Upper("name"), name="gin_trgm_ops"), name="customer_name_trgm"),
            GinIndex(OpClass("phone", name="gin_trgm_ops"), name="customer_phone_trgm"),
            GinIndex(OpClass("alt_phone", name="gin_trgm_ops"), name="customer_alt_phone_trgm"),
            models.Index(fields=["email"], name="customer_email_idx", condition=~Q(email="")),
        ]
        constraints = [
            models.CheckConstraint(condition=~Q(merged_into=models.F("id")), name="customer_not_merged_into_self"),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def is_merged(self) -> bool:
        return self.merged_into_id is not None
