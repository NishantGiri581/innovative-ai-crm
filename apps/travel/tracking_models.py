from datetime import timedelta

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

EXPIRY_WINDOW = timedelta(days=30)
APPOINTMENT_WINDOW = timedelta(days=7)


def expiry_notice(expires_on, today):
    if expires_on is None:
        return ""
    if expires_on < today:
        return "Expired"
    if expires_on == today:
        return "Expires today"
    return "Expires soon" if expires_on - today <= EXPIRY_WINDOW else ""


class TravelConsent(models.Model):
    customer = models.OneToOneField("customers.Customer", on_delete=models.PROTECT, related_name="travel_consent")
    granted = models.BooleanField(default=False)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Travel consent #{self.pk}"


class CustomerTravelRecord(models.Model):
    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT)
    expires_on = models.DateField(null=True, blank=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ["-id"]

    def __str__(self):
        return f"{self._meta.verbose_name} #{self.pk}"


class VisaApplication(CustomerTravelRecord):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        ISSUED = "issued", "Issued"
        REFUSED = "refused", "Refused"
        CANCELLED = "cancelled", "Cancelled"

    applicant = models.CharField(max_length=150)
    passport_ciphertext = models.BinaryField()
    passport_expires_on = models.DateField(null=True, blank=True)
    visa_type = models.CharField(max_length=80)
    destination = models.CharField(max_length=100)
    submitted_on = models.DateField(null=True, blank=True)
    appointment_on = models.DateField(null=True, blank=True, db_index=True)
    appointment_completed = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)

    def expiry_notice(self, today=None):
        return (
            expiry_notice(self.expires_on, today or timezone.localdate()) if self.status == self.Status.ISSUED else ""
        )

    def appointment_notice(self, today=None):
        if (
            not self.appointment_on
            or self.appointment_completed
            or self.status not in {self.Status.DRAFT, self.Status.SUBMITTED}
        ):
            return ""
        today = today or timezone.localdate()
        if self.appointment_on < today:
            return "Appointment overdue"
        if self.appointment_on == today:
            return "Appointment today"
        return "Appointment soon" if self.appointment_on - today <= APPOINTMENT_WINDOW else ""


class TravelInsurance(CustomerTravelRecord):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        CANCELLED = "cancelled", "Cancelled"

    policy_ciphertext = models.BinaryField()
    provider = models.CharField(max_length=120)
    coverage = models.CharField(max_length=250)
    premium = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)])
    currency = models.CharField(max_length=3)
    starts_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)

    def expiry_notice(self, today=None):
        return (
            expiry_notice(self.expires_on, today or timezone.localdate()) if self.status == self.Status.ACTIVE else ""
        )


class CustomerTravelDocument(CustomerTravelRecord):
    class Kind(models.TextChoices):
        PASSPORT = "passport", "Passport"
        VISA = "visa", "Visa"
        INSURANCE = "insurance", "Travel insurance"
        SUPPORTING = "supporting", "Supporting document"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    reference_ciphertext = models.BinaryField(blank=True)
    file_ciphertext = models.BinaryField(blank=True)
    file_extension = models.CharField(max_length=4, blank=True)

    class Meta(CustomerTravelRecord.Meta):
        permissions = [("access_travel_documents", "Can access customer travel documents in scope")]

    def expiry_notice(self, today=None):
        return expiry_notice(self.expires_on, today or timezone.localdate())
