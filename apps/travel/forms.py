import datetime as dt
from decimal import Decimal

from django import forms
from django.utils import timezone

from apps.leads.forms import limit_number, money_field

from .models import Currency, TravelEnquiry

MAX_YEARS_AHEAD = 3


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class TravelEnquiryForm(forms.ModelForm):
    class Meta:
        model = TravelEnquiry
        fields = [
            "destination",
            "departure_city",
            "travel_start",
            "travel_end",
            "travellers",
            "budget",
            "package_requirements",
            "itinerary_notes",
        ]
        widgets = {
            "destination": forms.TextInput(attrs={"placeholder": "e.g. Goa"}),
            "departure_city": forms.TextInput(attrs={"placeholder": "e.g. Mumbai"}),
            "travel_start": DateInput(),
            "travel_end": DateInput(),
            "package_requirements": forms.Textarea(
                attrs={"rows": 2, "placeholder": "Hotel category, meals, transfers, sightseeing…"}
            ),
            "itinerary_notes": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {"travellers": "Travellers", "budget": "Budget (₹)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        limit_number(self.fields["travellers"], min_value=1, max_value=999)
        money_field(self.fields["budget"])
        self._stored = (self.instance.travel_start, self.instance.travel_end) if self.instance.pk else (None, None)

    def clean_destination(self):
        return " ".join(self.cleaned_data["destination"].split())

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("travel_start"), cleaned.get("travel_end")
        today = timezone.localdate()
        limit = today + dt.timedelta(days=365 * MAX_YEARS_AHEAD)  # safe on 29 February
        if end and not start:
            self.add_error("travel_start", "Enter the start date as well.")
        if start and end and end < start:
            self.add_error("travel_end", "End date cannot be before the start date.")
        # Only new or changed dates must be in the future, so old enquiries stay editable.
        if start and start != self._stored[0] and start < today:
            self.add_error("travel_start", "Start date cannot be in the past.")
        for name, value in (("travel_start", start), ("travel_end", end)):
            if value and value > limit:
                self.add_error(name, f"Date must be within {MAX_YEARS_AHEAD} years.")
        return cleaned


class QuoteForm(forms.Form):
    quoted_amount = forms.DecimalField(label="Quoted amount", max_digits=12, decimal_places=2)
    quote_currency = forms.ChoiceField(label="Currency", choices=Currency.choices, initial=Currency.INR)
    quote_shared_on = forms.DateField(label="Quote shared on", widget=DateInput())

    def __init__(self, *args, lead_created=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.lead_created = lead_created
        money_field(self.fields["quoted_amount"])
        self.fields["quote_shared_on"].initial = timezone.localdate()

    def clean_quoted_amount(self):
        value = self.cleaned_data["quoted_amount"]
        if value <= 0:
            raise forms.ValidationError("Quoted amount must be more than zero.")
        return value.quantize(Decimal("0.01"))

    def clean_quote_shared_on(self):
        value = self.cleaned_data["quote_shared_on"]
        if value > timezone.localdate():
            raise forms.ValidationError("The quote date cannot be in the future.")
        if self.lead_created and value < timezone.localtime(self.lead_created).date() - dt.timedelta(days=1):
            raise forms.ValidationError("The quote date cannot be before the enquiry was created.")
        return value
