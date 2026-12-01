from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper


class Currency(models.TextChoices):
    INR = "INR", "INR ₹"
    USD = "USD", "USD $"
    EUR = "EUR", "EUR €"
    GBP = "GBP", "GBP £"
    AED = "AED", "AED"
    SGD = "SGD", "SGD"
    THB = "THB", "THB"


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
