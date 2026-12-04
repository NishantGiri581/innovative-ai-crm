from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower, Upper
from django.utils import timezone

from .tracking_models import (
    CustomerTravelDocument as CustomerTravelDocument,
)
from .tracking_models import (
    TravelConsent as TravelConsent,
)
from .tracking_models import (
    TravelInsurance as TravelInsurance,
)
from .tracking_models import (
    VisaApplication as VisaApplication,
)


class Currency(models.TextChoices):
    INR = "INR", "INR ₹"
    USD = "USD", "USD $"
    EUR = "EUR", "EUR €"
    GBP = "GBP", "GBP £"
    AED = "AED", "AED"
    SGD = "SGD", "SGD"
    THB = "THB", "THB"


class Destination(models.Model):
    name = models.CharField(max_length=120)
    country = models.CharField(max_length=80)
    state = models.CharField(max_length=80, blank=True)
    code = models.CharField(max_length=20)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["country", "state", "name"]
        constraints = [
            models.UniqueConstraint(Upper("code"), name="destination_code_unique_ci"),
        ]

    def __str__(self) -> str:
        return f"{self.name}, {self.country}"


class TravelPackage(models.Model):
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=160)
    destination = models.ForeignKey(Destination, on_delete=models.PROTECT, related_name="packages")
    duration_nights = models.PositiveSmallIntegerField()
    duration_days = models.PositiveSmallIntegerField()
    selling_price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.INR)
    inclusions = models.TextField(blank=True)
    exclusions = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "code"]
        constraints = [
            models.UniqueConstraint(Upper("code"), name="travelpackage_code_unique_ci"),
            models.CheckConstraint(condition=Q(duration_nights__gte=0), name="travelpackage_nights_gte_0"),
            models.CheckConstraint(condition=Q(duration_days__gte=1), name="travelpackage_days_gte_1"),
            models.CheckConstraint(
                condition=Q(duration_nights__lte=F("duration_days")), name="travelpackage_nights_lte_days"
            ),
            models.CheckConstraint(condition=Q(selling_price__gt=0), name="travelpackage_price_gt_0"),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"


class TravelSupplier(models.Model):
    class Type(models.TextChoices):
        HOTEL = "hotel", "Hotel"
        AIRLINE = "airline", "Airline"
        TRANSPORT = "transport", "Transport"
        SIGHTSEEING = "sightseeing", "Sightseeing"
        VISA = "visa", "Visa"
        INSURANCE = "insurance", "Travel insurance"
        OTHER = "other", "Other"

    name = models.CharField(max_length=160)
    supplier_type = models.CharField(max_length=16, choices=Type.choices, default=Type.OTHER)
    contact_name = models.CharField(max_length=120, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    city = models.CharField(max_length=80, blank=True)
    service_email = models.EmailField("traveller-facing email", blank=True)
    service_phone = models.CharField("traveller-facing phone", max_length=40, blank=True)
    gstin = models.CharField("GSTIN", max_length=15, blank=True)
    contract_reference = models.CharField(max_length=120, blank=True)
    contract_start = models.DateField(null=True, blank=True)
    contract_expiry = models.DateField(null=True, blank=True)
    document_reference = models.CharField(max_length=120, blank=True)
    settlement_terms = models.CharField(max_length=250, blank=True)
    settlement_currency = models.CharField(max_length=3, choices=Currency.choices, blank=True)
    settlement_reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(Upper("name"), name="travel_supplier_name_unique_ci"),
            models.CheckConstraint(
                condition=Q(contract_start__isnull=True)
                | Q(contract_expiry__isnull=True)
                | Q(contract_expiry__gte=F("contract_start")),
                name="travel_supplier_contract_dates_ordered",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class TravelEnquiry(models.Model):
    """Travel-specific details for a lead in the Tour & Travel pipeline.

    Kept in its own table so shared lead and customer screens stay compact.
    """

    lead = models.OneToOneField("leads.Lead", on_delete=models.CASCADE, primary_key=True, related_name="travel")
    destination = models.CharField(max_length=120)
    departure_city = models.CharField(max_length=80, blank=True)
    travel_start = models.DateField("tentative start date", null=True, blank=True)
    travel_end = models.DateField("tentative end date", null=True, blank=True)
    travellers = models.PositiveSmallIntegerField("number of travellers", default=1)
    budget = models.DecimalField("budget (INR)", max_digits=12, decimal_places=2, null=True, blank=True)
    package_requirements = models.TextField(blank=True)
    itinerary_notes = models.TextField(blank=True)

    quoted_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    quote_currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.INR)
    quote_shared_on = models.DateField(null=True, blank=True)
    package = models.ForeignKey(
        "travel.TravelPackage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enquiries",
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "travel enquiries"
        indexes = [models.Index(fields=["travel_start"], name="travel_start_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(travel_start__isnull=True)
                | Q(travel_end__isnull=True)
                | Q(travel_end__gte=F("travel_start")),
                name="travel_end_after_start",
            ),
            models.CheckConstraint(condition=Q(travellers__gte=1), name="travel_travellers_gte_1"),
            models.CheckConstraint(condition=Q(travellers__lte=999), name="travel_travellers_lte_999"),
            models.CheckConstraint(condition=Q(budget__isnull=True) | Q(budget__gte=0), name="travel_budget_gte_0"),
            models.CheckConstraint(
                condition=(Q(quoted_amount__isnull=True) & Q(quote_shared_on__isnull=True))
                | (Q(quoted_amount__gt=0) & Q(quote_shared_on__isnull=False)),
                name="travel_quote_complete",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.destination} for {self.travellers}"

    @property
    def has_quote(self) -> bool:
        return self.quoted_amount is not None


class TravelBooking(models.Model):
    """A confirmed booking for a travel enquiry. One per deal (and so one per enquiry).

    The agreed package amount is ``deal.amount``; payments are ``deal.payments``.
    Cancelling keeps the row, the deal and all payment entries (status changes only).
    """

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        COMPLETED = "completed", "Trip completed"
        CANCELLED = "cancelled", "Cancelled"

    deal = models.OneToOneField("sales.Deal", on_delete=models.PROTECT, primary_key=True, related_name="booking")
    reference = models.CharField("booking reference", max_length=40)
    destination = models.CharField(max_length=120)
    trip_start = models.DateField()
    trip_end = models.DateField()
    travellers = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CONFIRMED)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["status", "trip_start"], name="booking_status_start_idx")]
        constraints = [
            models.UniqueConstraint(Upper("reference"), name="booking_reference_unique_ci"),
            models.CheckConstraint(condition=Q(trip_end__gte=F("trip_start")), name="booking_end_after_start"),
            models.CheckConstraint(
                condition=Q(travellers__gte=1, travellers__lte=999), name="booking_travellers_range"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reference} · {self.destination}"


class FixedDeparture(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"
        CANCELLED = "cancelled", "Cancelled"

    code = models.CharField(max_length=30)
    package = models.ForeignKey(TravelPackage, on_delete=models.PROTECT, related_name="fixed_departures")
    departure_date = models.DateField()
    return_date = models.DateField()
    total_seats = models.PositiveSmallIntegerField()
    booked_seats = models.PositiveSmallIntegerField(default=0)
    selling_price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.INR)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["departure_date", "code"]
        constraints = [
            models.UniqueConstraint(Upper("code"), name="fixeddeparture_code_unique_ci"),
            models.CheckConstraint(
                condition=Q(return_date__gte=F("departure_date")), name="fixeddeparture_dates_valid"
            ),
            models.CheckConstraint(condition=Q(total_seats__gte=1), name="fixeddeparture_total_seats_gte_1"),
            models.CheckConstraint(
                condition=Q(booked_seats__lte=F("total_seats")), name="fixeddeparture_booked_lte_total"
            ),
            models.CheckConstraint(condition=Q(selling_price__gt=0), name="fixeddeparture_price_gt_0"),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.departure_date:%d %b %Y}"

    @property
    def seats_remaining(self) -> int:
        if self.status != self.Status.OPEN:
            return 0
        return max(self.total_seats - self.booked_seats, 0)


class GroupTour(models.Model):
    class Status(models.TextChoices):
        PLANNING = "planning", "Planning"
        CONFIRMED = "confirmed", "Confirmed"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    fixed_departure = models.OneToOneField(
        FixedDeparture,
        on_delete=models.PROTECT,
        primary_key=True,
        related_name="group_tour",
    )
    reference = models.CharField(max_length=40)
    tour_leader = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PLANNING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["fixed_departure__departure_date", "reference"]
        constraints = [
            models.UniqueConstraint(Upper("reference"), name="grouptour_reference_unique_ci"),
        ]

    def __str__(self) -> str:
        return f"{self.reference} · {self.fixed_departure.code}"


class ItineraryRevision(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SHARED = "shared", "Shared with customer"
        FINAL = "final", "Final"

    lead = models.ForeignKey(
        "leads.Lead",
        on_delete=models.PROTECT,
        related_name="itinerary_revisions",
    )
    version = models.PositiveIntegerField()
    title = models.CharField(max_length=160)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    shared_at = models.DateTimeField(null=True, blank=True)
    finalized_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["lead", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["lead", "version"], name="itinerary_revision_unique"),
            models.CheckConstraint(condition=Q(version__gte=1), name="itinerary_version_gte_1"),
        ]

    def __str__(self) -> str:
        return f"Itinerary v{self.version} · {self.title}"

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.only("status", "title", "notes", "lead_id", "version").get(pk=self.pk)
            if previous.status == self.Status.FINAL:
                raise ValueError("Final itineraries are immutable.")
            if previous.status == self.Status.SHARED:
                if (
                    previous.title != self.title
                    or previous.notes != self.notes
                    or previous.lead_id != self.lead_id
                    or previous.version != self.version
                    or self.status not in {self.Status.SHARED, self.Status.FINAL}
                ):
                    raise ValueError("Shared itineraries cannot be edited; create a new revision.")
        super().save(*args, **kwargs)


class Quotation(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SHARED = "shared", "Shared with customer"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        EXPIRED = "expired", "Expired"

    lead = models.ForeignKey(
        "leads.Lead",
        on_delete=models.PROTECT,
        related_name="quotations",
    )
    version = models.PositiveIntegerField()
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.INR)
    valid_until = models.DateField()
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    tax = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    grand_total = models.DecimalField(max_digits=12, decimal_places=2)
    inclusions = models.TextField(blank=True)
    exclusions = models.TextField(blank=True)
    terms = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    approved_by_name = models.CharField(max_length=160, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=300, blank=True)
    supplier_cost_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    markup_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"))
    markup_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    costing_applied = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["lead", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["lead", "version"], name="quotation_lead_version_unique"),
            models.CheckConstraint(condition=Q(version__gte=1), name="quotation_version_gte_1"),
            models.CheckConstraint(condition=Q(subtotal__gte=0), name="quotation_subtotal_gte_0"),
            models.CheckConstraint(condition=Q(discount__gte=0), name="quotation_discount_gte_0"),
            models.CheckConstraint(condition=Q(tax__gte=0), name="quotation_tax_gte_0"),
            models.CheckConstraint(condition=Q(grand_total__gte=0), name="quotation_grand_total_gte_0"),
            models.CheckConstraint(
                condition=Q(discount__lte=F("subtotal")),
                name="quotation_discount_lte_subtotal",
            ),
            models.CheckConstraint(
                condition=Q(grand_total=F("subtotal") - F("discount") + F("tax")),
                name="quotation_grand_total_formula",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["draft", "shared", "accepted", "rejected", "expired"]),
                name="quotation_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status="accepted",
                        approved_by_name__regex=r"\S",
                        approved_at__isnull=False,
                        rejection_reason="",
                    )
                    | Q(
                        status="rejected",
                        approved_by_name="",
                        approved_at__isnull=True,
                        rejection_reason__regex=r"\S",
                    )
                    | Q(
                        status__in=["draft", "shared", "expired"],
                        approved_by_name="",
                        approved_at__isnull=True,
                        rejection_reason="",
                    )
                ),
                name="quotation_status_metadata_valid",
            ),
            models.CheckConstraint(
                condition=Q(supplier_cost_total__gte=0),
                name="quotation_supplier_cost_total_gte_0",
            ),
            models.CheckConstraint(condition=Q(markup_percent__gte=0), name="quotation_markup_percent_gte_0"),
            models.CheckConstraint(
                condition=Q(markup_percent__lte=Decimal("1000")),
                name="quotation_markup_percent_lte_1000",
            ),
            models.CheckConstraint(condition=Q(markup_amount__gte=0), name="quotation_markup_amount_gte_0"),
            models.CheckConstraint(
                condition=Q(costing_applied=False) | Q(subtotal=F("supplier_cost_total") + F("markup_amount")),
                name="quotation_costing_totals_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"Quotation v{self.version} · {self.currency} {self.grand_total}"

    def save(self, *args, **kwargs):
        if self.pk:
            previous = (
                type(self)
                .objects.only(
                    "status",
                    "lead_id",
                    "version",
                    "created_by_id",
                    "created_at",
                    "currency",
                    "valid_until",
                    "subtotal",
                    "discount",
                    "tax",
                    "grand_total",
                    "inclusions",
                    "exclusions",
                    "terms",
                    "supplier_cost_total",
                    "markup_percent",
                    "markup_amount",
                    "costing_applied",
                )
                .get(pk=self.pk)
            )
            if (
                previous.lead_id != self.lead_id
                or previous.version != self.version
                or previous.created_by_id != self.created_by_id
                or previous.created_at != self.created_at
            ):
                raise ValueError("Quotation identity is immutable.")
            if previous.status in {self.Status.ACCEPTED, self.Status.REJECTED, self.Status.EXPIRED}:
                raise ValueError("Terminal quotations are immutable.")
            snapshot_fields = (
                "currency",
                "valid_until",
                "subtotal",
                "discount",
                "tax",
                "grand_total",
                "inclusions",
                "exclusions",
                "terms",
                "supplier_cost_total",
                "markup_percent",
                "markup_amount",
                "costing_applied",
            )
            if previous.status == self.Status.SHARED and any(
                getattr(previous, field) != getattr(self, field) for field in snapshot_fields
            ):
                raise ValueError("Shared quotations cannot be edited; create a new revision.")
            allowed_transitions = {
                self.Status.DRAFT: {self.Status.DRAFT, self.Status.SHARED, self.Status.EXPIRED},
                self.Status.SHARED: {
                    self.Status.SHARED,
                    self.Status.ACCEPTED,
                    self.Status.REJECTED,
                    self.Status.EXPIRED,
                },
            }
            if self.status not in allowed_transitions[previous.status]:
                raise ValueError("Invalid quotation status transition.")
            if self.status == self.Status.EXPIRED and self.valid_until >= timezone.localdate():
                raise ValueError("Quotation cannot expire before its validity date.")
            if previous.status == self.Status.SHARED and self.status == self.Status.SHARED:
                metadata_fields = ("approved_by_name", "approved_at", "rejection_reason")
                if any(getattr(previous, field) != getattr(self, field) for field in metadata_fields):
                    raise ValueError("Shared quotation approval metadata cannot be edited.")
        super().save(*args, **kwargs)


class SupplierCostLine(models.Model):
    class Category(models.TextChoices):
        HOTEL = "hotel", "Hotel"
        AIRFARE = "airfare", "Airfare"
        TRANSPORT = "transport", "Transport"
        SIGHTSEEING = "sightseeing", "Sightseeing"
        VISA = "visa", "Visa"
        INSURANCE = "insurance", "Travel insurance"
        OTHER = "other", "Other"

    quotation = models.ForeignKey(Quotation, on_delete=models.PROTECT, related_name="cost_lines")
    supplier = models.ForeignKey(TravelSupplier, on_delete=models.PROTECT, related_name="cost_lines")
    category = models.CharField(max_length=16, choices=Category.choices, default=Category.OTHER)
    description = models.CharField(max_length=200)
    quantity = models.DecimalField(max_digits=10, decimal_places=3, default=Decimal("1"))
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["category", "supplier__name", "pk"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="supplier_cost_quantity_gt_0"),
            models.CheckConstraint(condition=Q(unit_cost__gt=0), name="supplier_cost_unit_cost_gt_0"),
        ]

    def __str__(self) -> str:
        return f"{self.supplier.name} · {self.description}"

    def save(self, *args, **kwargs):
        quotation = Quotation.objects.select_for_update().filter(pk=self.quotation_id).first()
        if quotation is None:
            raise ValueError("Cost line quotation does not exist.")
        if quotation.status != Quotation.Status.DRAFT:
            raise ValueError("Supplier costs can only be edited while the quotation is a draft.")
        if self.pk:
            previous = type(self).objects.only("quotation_id").get(pk=self.pk)
            if previous.quotation_id != self.quotation_id:
                raise ValueError("Supplier cost lines cannot be moved between quotations.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        quotation_status = Quotation.objects.filter(pk=self.quotation_id).values_list("status", flat=True).first()
        if quotation_status != Quotation.Status.DRAFT:
            raise ValueError("Supplier costs can only be removed while the quotation is a draft.")
        return super().delete(*args, **kwargs)

    @property
    def extended_cost(self) -> Decimal:
        return (self.quantity * self.unit_cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class ItineraryDay(models.Model):
    revision = models.ForeignKey(
        ItineraryRevision,
        on_delete=models.CASCADE,
        related_name="days",
    )
    day_number = models.PositiveSmallIntegerField()
    date = models.DateField(null=True, blank=True)
    title = models.CharField(max_length=160)
    destination = models.CharField(max_length=120, blank=True)
    activities = models.TextField(blank=True)
    hotel = models.CharField(max_length=160, blank=True)
    meals = models.CharField(max_length=200, blank=True)
    transfer = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)
    position = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "day_number", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["revision", "day_number"], name="itinerary_day_unique"),
            models.CheckConstraint(condition=Q(day_number__gte=1), name="itinerary_day_gte_1"),
        ]

    def __str__(self) -> str:
        return f"Day {self.day_number} · {self.title}"

    def save(self, *args, **kwargs):
        if self.revision_id:
            if self.pk:
                current_status = type(self).objects.select_related("revision").get(pk=self.pk).revision.status
            else:
                current_status = ItineraryRevision.objects.only("status").get(pk=self.revision_id).status
            if current_status != ItineraryRevision.Status.DRAFT:
                raise ValueError("Shared or final itinerary days are immutable.")
        super().save(*args, **kwargs)


class HotelReservation(models.Model):
    """A manual hotel stay record, not an automated availability check."""

    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"
        COMPLETED = "completed", "Completed"

    class ConfirmationBasis(models.TextChoices):
        AGENCY_RECORDED = "agency_recorded", "Agency recorded — not supplier verified"
        SUPPLIER_CONFIRMED = "supplier_confirmed", "Supplier confirmed — recorded manually"

    booking = models.ForeignKey(TravelBooking, on_delete=models.PROTECT, related_name="hotel_reservations")
    supplier = models.ForeignKey(TravelSupplier, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    hotel_name = models.CharField(max_length=160)
    location = models.CharField(max_length=160)
    room_category = models.CharField(max_length=120)
    rooms = models.PositiveSmallIntegerField(default=1)
    occupants = models.PositiveSmallIntegerField()
    check_in = models.DateField()
    check_out = models.DateField()
    meals = models.CharField(max_length=160, blank=True)
    reference_number = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.REQUESTED)
    confirmation_basis = models.CharField(
        max_length=20,
        choices=ConfirmationBasis.choices,
        default=ConfirmationBasis.AGENCY_RECORDED,
    )
    created_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="hotel_reservations_created"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["check_in", "id"]
        indexes = [models.Index(fields=["booking", "check_in"], name="hotel_booking_checkin_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(check_out__gt=F("check_in")), name="hotel_checkout_after_checkin"),
            models.CheckConstraint(condition=Q(occupants__gte=1, occupants__lte=999), name="hotel_occupants_range"),
            models.CheckConstraint(condition=Q(rooms__gte=1, rooms__lte=999), name="hotel_rooms_range"),
            models.CheckConstraint(condition=Q(rooms__lte=F("occupants")), name="hotel_rooms_lte_occupants"),
            models.CheckConstraint(
                condition=~Q(confirmation_basis="supplier_confirmed")
                | (Q(status__in=["confirmed", "cancelled", "completed"]) & ~Q(reference_number="")),
                name="hotel_supplier_confirmation_evidence",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.hotel_name} · {self.check_in:%d %b %Y}"


class ManualTravelService(models.Model):
    """Operational records kept alongside an enquiry and its itinerary."""

    class Kind(models.TextChoices):
        FLIGHT = "flight", "Flight"
        TRANSPORT = "transport", "Transport"
        SIGHTSEEING = "sightseeing", "Sightseeing"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        REQUESTED = "requested", "Requested"
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"
        COMPLETED = "completed", "Completed"

    class Basis(models.TextChoices):
        MANUAL = "manual", "Agency entry"
        VENDOR = "vendor", "Vendor confirmation recorded by staff"

    class TransportType(models.TextChoices):
        PICKUP = "pickup", "Pickup"
        DROP = "drop", "Drop-off"
        INTERCITY = "intercity", "Intercity transfer"

    lead = models.ForeignKey("leads.Lead", on_delete=models.PROTECT, related_name="manual_travel_services")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    confirmation_basis = models.CharField(max_length=6, choices=Basis.choices, default=Basis.MANUAL)
    provider = models.CharField(max_length=160)
    supplier = models.ForeignKey(TravelSupplier, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    reference = models.CharField(max_length=80, blank=True)
    origin = models.CharField(max_length=120, blank=True)
    destination = models.CharField(max_length=120, blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    passengers = models.PositiveSmallIntegerField(default=1)
    transport_type = models.CharField(max_length=10, choices=TransportType.choices, blank=True)
    driver = models.CharField(max_length=120, blank=True)
    activity = models.CharField(max_length=160, blank=True)
    itinerary_day = models.ForeignKey(ItineraryDay, on_delete=models.PROTECT, null=True, blank=True)
    package = models.ForeignKey(TravelPackage, on_delete=models.PROTECT, null=True, blank=True)
    cancel_reason = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["starts_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(ends_at__isnull=True) | Q(ends_at__gt=F("starts_at")),
                name="manual_travel_end_after_start",
            ),
            models.CheckConstraint(condition=Q(passengers__range=(1, 999)), name="manual_travel_passenger_range"),
            models.CheckConstraint(
                condition=~Q(confirmation_basis="vendor")
                | (Q(status__in=["confirmed", "cancelled", "completed"]) & ~Q(reference="")),
                name="manual_travel_vendor_evidence",
            ),
            models.CheckConstraint(
                condition=(Q(status="cancelled") & ~Q(cancel_reason=""))
                | (~Q(status="cancelled") & Q(cancel_reason="")),
                name="manual_travel_cancellation_reason",
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind="flight", ends_at__isnull=False) & ~Q(origin="") & ~Q(destination="")
                    | Q(kind="transport", transport_type__in=["pickup", "drop", "intercity"])
                    & ~Q(origin="")
                    & ~Q(destination="")
                    | Q(kind="sightseeing", itinerary_day__isnull=False, package__isnull=False) & ~Q(activity="")
                ),
                name="manual_travel_kind_fields",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.activity or self.provider}"


class VoucherVersion(models.Model):
    """A frozen, issued voucher. A revision inserts a separate row."""

    hotel = models.ForeignKey(HotelReservation, on_delete=models.PROTECT, null=True, related_name="voucher_versions")
    service = models.ForeignKey(
        ManualTravelService, on_delete=models.PROTECT, null=True, related_name="voucher_versions"
    )
    number = models.CharField(max_length=32)
    version = models.PositiveIntegerField()
    snapshot = models.JSONField()
    pdf = models.BinaryField()
    issued_at = models.DateTimeField()
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.CheckConstraint(
                condition=Q(hotel__isnull=False, service__isnull=True) | Q(hotel__isnull=True, service__isnull=False),
                name="voucher_exactly_one_reservation",
            ),
            models.CheckConstraint(condition=Q(version__gte=1), name="voucher_version_positive"),
            models.UniqueConstraint(fields=["hotel", "version"], name="voucher_hotel_version_unique"),
            models.UniqueConstraint(fields=["service", "version"], name="voucher_service_version_unique"),
            models.UniqueConstraint(fields=["number", "version"], name="voucher_number_version_unique"),
        ]

    def __str__(self):
        return f"{self.number} v{self.version}"


class TravelCancellation(models.Model):
    lead = models.OneToOneField("leads.Lead", on_delete=models.PROTECT, related_name="travel_cancellation")
    reason = models.CharField(max_length=200)
    supplier_penalty = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    eligible_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    cancelled_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="travel_cancellation_requires_reason"),
            models.CheckConstraint(
                condition=Q(supplier_penalty__isnull=True) | Q(supplier_penalty__gte=0),
                name="travel_cancel_penalty_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(eligible_amount__isnull=True) | Q(eligible_amount__gte=0),
                name="travel_cancel_eligibility_nonnegative",
            ),
        ]

    def __str__(self):
        return f"Travel cancellation #{self.pk}"


class TravelRefund(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        PAID = "paid", "Payout recorded"

    cancellation = models.OneToOneField(TravelCancellation, on_delete=models.PROTECT, related_name="refund")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=200, blank=True)
    paid_on = models.DateField(null=True, blank=True, db_index=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    recorded_at = models.DateTimeField(null=True, blank=True)
    reference = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="travel_refund_amount_positive"),
            models.CheckConstraint(
                condition=Q(status="pending", reviewed_at__isnull=True, reviewed_by__isnull=True)
                | Q(status__in=["approved", "rejected", "paid"], reviewed_at__isnull=False, reviewed_by__isnull=False),
                name="travel_refund_review_consistent",
            ),
            models.CheckConstraint(
                condition=Q(status="paid", paid_on__isnull=False, recorded_by__isnull=False, recorded_at__isnull=False)
                & ~Q(reference="")
                | ~Q(status="paid")
                & Q(paid_on__isnull=True, recorded_by__isnull=True, recorded_at__isnull=True, reference=""),
                name="travel_refund_payout_consistent",
            ),
            models.UniqueConstraint(
                Lower("reference"), condition=Q(status="paid"), name="travel_refund_unique_reference"
            ),
        ]

    def __str__(self):
        return f"Travel refund #{self.pk}"


class InvoiceSeries(models.Model):
    fiscal_year = models.PositiveSmallIntegerField(primary_key=True)
    last_number = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"Invoice series {self.fiscal_year}"


class TravelInvoice(models.Model):
    lead = models.OneToOneField("leads.Lead", on_delete=models.PROTECT, related_name="travel_invoice")
    quotation = models.ForeignKey(Quotation, null=True, blank=True, on_delete=models.PROTECT)
    number = models.CharField(max_length=16, unique=True)
    issued_on = models.DateField()
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    due_on = models.DateField()
    currency = models.CharField(max_length=3, default="INR")
    seller_name = models.CharField(max_length=150)
    seller_address = models.TextField(blank=True)
    seller_gstin = models.CharField(max_length=15, blank=True)
    sac = models.CharField(max_length=6, blank=True)
    customer_name = models.CharField(max_length=150)
    billing_address = models.TextField(blank=True)
    customer_gstin = models.CharField(max_length=15, blank=True)
    place_of_supply = models.CharField(max_length=2, blank=True)
    supply_name = models.CharField(max_length=80, blank=True)
    description = models.CharField(max_length=200)
    booking_reference = models.CharField(max_length=40, blank=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    discount = models.DecimalField(max_digits=12, decimal_places=2)
    taxable_amount = models.DecimalField(max_digits=12, decimal_places=2)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2)
    cgst = models.DecimalField(max_digits=12, decimal_places=2)
    sgst = models.DecimalField("SGST / UTGST", max_digits=12, decimal_places=2)
    igst = models.DecimalField(max_digits=12, decimal_places=2)
    total = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    due_on__gte=F("issued_on"),
                    total__gt=0,
                    taxable_amount__gte=0,
                    discount__gte=0,
                    cgst__gte=0,
                    sgst__gte=0,
                    igst__gte=0,
                    gst_rate__gte=0,
                    currency="INR",
                ),
                name="travel_invoice_amounts_and_dates",
            ),
            models.CheckConstraint(
                condition=Q(
                    taxable_amount=F("subtotal") - F("discount"),
                    total=F("taxable_amount") + F("cgst") + F("sgst") + F("igst"),
                ),
                name="travel_invoice_total_consistent",
            ),
        ]

    def __str__(self):
        return self.number


class BookingInstallment(models.Model):
    invoice = models.ForeignKey(TravelInvoice, on_delete=models.PROTECT, related_name="installments")
    position = models.PositiveSmallIntegerField()
    due_on = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["invoice", "position"], name="booking_installment_position_unique"),
            models.CheckConstraint(condition=Q(position__gt=0, amount__gt=0), name="booking_installment_positive"),
        ]

    def __str__(self):
        return f"{self.invoice_id} / installment {self.position}"


class InvoicePayment(models.Model):
    invoice = models.ForeignKey(TravelInvoice, on_delete=models.PROTECT, related_name="reconciliations")
    payment = models.OneToOneField("sales.Payment", on_delete=models.PROTECT, related_name="invoice_reconciliation")
    razorpay_event = models.OneToOneField("integrations.InboundEvent", null=True, blank=True, on_delete=models.PROTECT)
    applied_on = models.DateTimeField(auto_now_add=True)
    applied_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    def __str__(self):
        return f"Invoice payment #{self.pk}"


class InstallmentApplication(models.Model):
    reconciliation = models.ForeignKey(InvoicePayment, on_delete=models.PROTECT, related_name="allocations")
    installment = models.ForeignKey(BookingInstallment, on_delete=models.PROTECT, related_name="applications")
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["reconciliation", "installment"], name="installment_application_unique"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="installment_application_positive"),
        ]

    def __str__(self):
        return f"Installment application #{self.pk}"


class CreditNoteSeries(models.Model):
    fiscal_year = models.PositiveSmallIntegerField(primary_key=True)
    last_number = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"Credit note series {self.fiscal_year}"


class CreditNote(models.Model):
    invoice = models.ForeignKey(TravelInvoice, on_delete=models.PROTECT, related_name="credit_notes")
    cancellation = models.ForeignKey(TravelCancellation, on_delete=models.PROTECT, related_name="credit_notes")
    number = models.CharField(max_length=16, unique=True)
    issued_on = models.DateField()
    reason = models.CharField(max_length=200)
    taxable_amount = models.DecimalField(max_digits=12, decimal_places=2)
    cgst = models.DecimalField(max_digits=12, decimal_places=2)
    sgst = models.DecimalField(max_digits=12, decimal_places=2)
    igst = models.DecimalField(max_digits=12, decimal_places=2)
    total = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    taxable_amount__gt=0,
                    cgst__gte=0,
                    sgst__gte=0,
                    igst__gte=0,
                    total=F("taxable_amount") + F("cgst") + F("sgst") + F("igst"),
                ),
                name="travel_credit_note_totals",
            ),
        ]

    def __str__(self):
        return self.number


class FinanceEntry(models.Model):
    """Append-only INR trip journal. Voids point to the original row."""

    class Kind(models.TextChoices):
        CREDIT = "credit", "Credit note"
        REFUND_PAID = "refund_paid", "Refund payout"
        REFUND_RECONCILED = "refund_reconciled", "Refund reconciliation"
        BILL = "vendor_bill", "Vendor bill"
        ADVANCE = "vendor_advance", "Vendor advance"
        SETTLEMENT = "vendor_settlement", "Vendor settlement"
        APPLICATION = "advance_application", "Apply vendor advance"
        EXPENSE = "expense", "Expense"
        VOID = "void", "Void"

    lead = models.ForeignKey("leads.Lead", on_delete=models.PROTECT, related_name="finance_entries")
    kind = models.CharField(max_length=24, choices=Kind.choices)
    posted_on = models.DateField()
    due_on = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.CharField(max_length=80, blank=True)
    description = models.CharField(max_length=200, blank=True)
    vendor = models.ForeignKey(TravelSupplier, on_delete=models.PROTECT, null=True, blank=True)
    bill = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="bill_movements")
    advance = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="advance_movements"
    )
    note = models.OneToOneField(CreditNote, on_delete=models.PROTECT, null=True, blank=True, related_name="entry")
    refund = models.ForeignKey(TravelRefund, on_delete=models.PROTECT, null=True, blank=True, related_name="journal")
    original = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="void_entry")
    token = models.UUIDField(unique=True, null=True, blank=True)
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-posted_on", "-pk"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="travel_finance_positive"),
            models.CheckConstraint(
                condition=Q(
                    kind__in=[
                        "credit",
                        "refund_paid",
                        "refund_reconciled",
                        "vendor_bill",
                        "vendor_advance",
                        "vendor_settlement",
                        "advance_application",
                        "expense",
                        "void",
                    ]
                ),
                name="travel_finance_kind_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    kind__in=["vendor_bill", "vendor_advance", "vendor_settlement", "advance_application"],
                    vendor__isnull=False,
                )
                | (
                    ~Q(kind__in=["vendor_bill", "vendor_advance", "vendor_settlement", "advance_application"])
                    & Q(vendor__isnull=True)
                ),
                name="travel_finance_vendor_shape",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=["vendor_settlement", "advance_application"], bill__isnull=False)
                | (~Q(kind__in=["vendor_settlement", "advance_application"]) & Q(bill__isnull=True)),
                name="travel_finance_bill_shape",
            ),
            models.CheckConstraint(
                condition=Q(kind="advance_application", advance__isnull=False)
                | (~Q(kind="advance_application") & Q(advance__isnull=True)),
                name="travel_finance_advance_shape",
            ),
            models.CheckConstraint(
                condition=~Q(
                    kind__in=["vendor_bill", "vendor_advance", "vendor_settlement", "refund_paid", "refund_reconciled"]
                )
                | ~Q(reference=""),
                name="travel_finance_reference_required",
            ),
            models.CheckConstraint(
                condition=Q(kind="vendor_bill", due_on__isnull=False, due_on__gte=F("posted_on"))
                | (~Q(kind="vendor_bill") & Q(due_on__isnull=True)),
                name="travel_finance_bill_due_date",
            ),
            models.CheckConstraint(
                condition=Q(kind="void", original__isnull=False) | (~Q(kind="void") & Q(original__isnull=True)),
                name="travel_finance_void_shape",
            ),
            models.CheckConstraint(
                condition=Q(kind="credit", note__isnull=False) | (~Q(kind="credit") & Q(note__isnull=True)),
                name="travel_finance_credit_shape",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=["refund_paid", "refund_reconciled"], refund__isnull=False)
                | (~Q(kind__in=["refund_paid", "refund_reconciled"]) & Q(refund__isnull=True)),
                name="travel_finance_refund_shape",
            ),
            models.UniqueConstraint(fields=["kind", "refund"], name="travel_finance_refund_once"),
            models.UniqueConstraint(
                Lower("reference"),
                "vendor",
                condition=Q(kind="vendor_bill"),
                name="travel_finance_vendor_bill_once",
            ),
            models.UniqueConstraint(
                Lower("reference"),
                condition=Q(kind__in=["vendor_advance", "vendor_settlement", "refund_paid"]),
                name="travel_finance_cash_reference_once",
            ),
            models.UniqueConstraint(
                Lower("reference"),
                condition=Q(kind="refund_reconciled"),
                name="travel_finance_statement_reference_once",
            ),
        ]

    def __str__(self):
        return f"Trip journal entry #{self.pk}"
