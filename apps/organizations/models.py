from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


class Business(models.Model):
    """The single business that owns this installation.

    One installation and one PostgreSQL database serve one customer business,
    so this table holds exactly one row (enforced by a check constraint).
    """

    class Vertical(models.TextChoices):
        TRAVEL = "travel", "Tour & travel"

    class GSTMode(models.TextChoices):
        UNCONFIGURED = "", "Not configured"
        NONE = "none", "Invoice without GST (unregistered)"
        GST = "gst", "Registered domestic GST"

    SINGLETON_ID = 1

    id = models.PositiveSmallIntegerField(primary_key=True, default=SINGLETON_ID, editable=False)
    name = models.CharField(max_length=150)
    vertical = models.CharField(max_length=20, choices=Vertical.choices, default=Vertical.TRAVEL)
    phone = models.CharField(max_length=20, blank=True)
    address = models.TextField(blank=True)
    gst_mode = models.CharField(max_length=4, choices=GSTMode.choices, blank=True, default=GSTMode.UNCONFIGURED)
    gstin = models.CharField("Seller GSTIN", max_length=15, blank=True)
    gst_rate = models.DecimalField("GST rate (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    gst_sac = models.CharField("Service accounting code", max_length=6, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "business"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="business_singleton"),
        ]

    def __str__(self) -> str:
        return self.name

    @classmethod
    def current(cls) -> "Business | None":
        return cls.objects.filter(pk=cls.SINGLETON_ID).first()


class Branch(models.Model):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="branches")
    name = models.CharField(max_length=120)
    code = models.SlugField(max_length=20, help_text="Short unique code, e.g. 'main' or 'andheri'.")
    phone = models.CharField(max_length=20, blank=True)
    address = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "branches"
        constraints = [
            models.UniqueConstraint(Lower("code"), name="branch_code_unique_ci"),
            models.UniqueConstraint(Lower("name"), name="branch_name_unique_ci"),
        ]

    def __str__(self) -> str:
        return self.name
