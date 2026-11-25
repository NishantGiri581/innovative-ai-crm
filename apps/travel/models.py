from django.db import models
from django.db.models import F, Q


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
