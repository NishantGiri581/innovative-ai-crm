import datetime as dt
import re
from decimal import Decimal

from django import forms
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.leads.forms import limit_number, money_field

from .models import (
    Currency,
    Destination,
    FixedDeparture,
    GroupTour,
    HotelReservation,
    SupplierCostLine,
    TravelEnquiry,
    TravelPackage,
    TravelSupplier,
)

MAX_YEARS_AHEAD = 3


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class DestinationForm(forms.ModelForm):
    class Meta:
        model = Destination
        fields = ["name", "country", "state", "code", "is_active"]

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_code(self):
        value = " ".join(self.cleaned_data["code"].split()).upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", value):
            raise forms.ValidationError("Use letters, numbers, hyphen or underscore.")
        if Destination.objects.filter(code__iexact=value).exclude(pk=getattr(self.instance, "pk", None)).exists():
            raise forms.ValidationError("A destination with this code already exists.")
        return value


class TravelPackageForm(forms.ModelForm):
    class Meta:
        model = TravelPackage
        fields = [
            "code",
            "name",
            "destination",
            "duration_nights",
            "duration_days",
            "selling_price",
            "currency",
            "inclusions",
            "exclusions",
            "is_active",
        ]
        widgets = {
            "inclusions": forms.Textarea(attrs={"rows": 3}),
            "exclusions": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["destination"].queryset = Destination.objects.filter(is_active=True)

    def clean_code(self):
        value = " ".join(self.cleaned_data["code"].split()).upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", value):
            raise forms.ValidationError("Use letters, numbers, hyphen or underscore.")
        if TravelPackage.objects.filter(code__iexact=value).exclude(pk=getattr(self.instance, "pk", None)).exists():
            raise forms.ValidationError("A package with this code already exists.")
        return value

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean(self):
        cleaned = super().clean()
        nights = cleaned.get("duration_nights")
        days = cleaned.get("duration_days")
        if nights is not None and days is not None and nights > days:
            self.add_error("duration_nights", "Nights cannot exceed the trip duration in days.")
        price = cleaned.get("selling_price")
        if price is not None and price <= 0:
            self.add_error("selling_price", "Selling price must be greater than zero.")
        return cleaned


class TravelSupplierForm(forms.ModelForm):
    gstin = forms.RegexField(
        r"\A[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]Z[A-Z0-9]\Z",
        label="GSTIN",
        required=False,
        max_length=15,
    )
    document_reference = forms.RegexField(
        r"\A[A-Za-z0-9][A-Za-z0-9._-]*\Z",
        max_length=120,
        required=False,
        help_text="Internal document ID from your protected archive.",
    )

    class Meta:
        model = TravelSupplier
        fields = [
            "name",
            "supplier_type",
            "contact_name",
            "email",
            "phone",
            "city",
            "service_email",
            "service_phone",
            "gstin",
            "contract_reference",
            "contract_start",
            "contract_expiry",
            "document_reference",
            "settlement_terms",
            "settlement_currency",
            "settlement_reference",
            "notes",
            "is_active",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
            "contract_start": DateInput(),
            "contract_expiry": DateInput(),
        }
        help_texts = {
            "service_email": "Contact shared on vouchers when linked to this vendor.",
            "service_phone": "Contact shared on vouchers when linked to this vendor.",
            "settlement_reference": (
                "Internal accounting reference. Keep bank details and credentials out of this field."
            ),
        }

    def clean_name(self):
        value = " ".join(self.cleaned_data["name"].split())
        if TravelSupplier.objects.filter(name__iexact=value).exclude(pk=getattr(self.instance, "pk", None)).exists():
            raise forms.ValidationError("A supplier with this name already exists.")
        return value

    def clean(self):
        data = super().clean()
        start, expiry = data.get("contract_start"), data.get("contract_expiry")
        if start and expiry and expiry < start:
            self.add_error("contract_expiry", "Contract expiry cannot precede the start date.")
        return data


def reservation_suppliers(supplier_type, current_id):
    return (
        TravelSupplier.objects.filter(supplier_type=supplier_type)
        .filter(Q(is_active=True) | Q(pk=current_id))
        .only("name")
    )


class SupplierCostLineForm(forms.ModelForm):
    quantity = forms.DecimalField(max_digits=10, decimal_places=3, min_value=Decimal("0.001"))

    class Meta:
        model = SupplierCostLine
        fields = ["supplier", "category", "description", "quantity", "unit_cost"]
        widgets = {"description": forms.TextInput(attrs={"maxlength": 200})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = TravelSupplier.objects.filter(is_active=True).order_by("name")
        money_field(self.fields["unit_cost"], min_value=Decimal("0.01"))

    def clean_description(self):
        return " ".join(self.cleaned_data["description"].split())

    def clean(self):
        cleaned = super().clean()
        quantity = cleaned.get("quantity")
        unit_cost = cleaned.get("unit_cost")
        if quantity is not None and unit_cost is not None:
            extended = (quantity * unit_cost).quantize(Decimal("0.01"))
            if extended > Decimal("9999999999.99"):
                self.add_error("unit_cost", "Extended supplier cost exceeds the supported amount.")
        return cleaned


class SupplierMarkupForm(forms.Form):
    markup_percent = forms.DecimalField(
        min_value=Decimal("0"),
        max_value=Decimal("1000"),
        max_digits=6,
        decimal_places=2,
    )


class FixedDepartureForm(forms.ModelForm):
    class Meta:
        model = FixedDeparture
        fields = [
            "code",
            "package",
            "departure_date",
            "return_date",
            "total_seats",
            "booked_seats",
            "selling_price",
            "currency",
            "status",
        ]
        widgets = {
            "departure_date": DateInput(),
            "return_date": DateInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["package"].queryset = TravelPackage.objects.filter(is_active=True).select_related("destination")
        money_field(self.fields["selling_price"], min_value=Decimal("0.01"))

    def clean_code(self):
        value = " ".join(self.cleaned_data["code"].split()).upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", value):
            raise forms.ValidationError("Use letters, numbers, hyphen or underscore.")
        if FixedDeparture.objects.filter(code__iexact=value).exclude(pk=getattr(self.instance, "pk", None)).exists():
            raise forms.ValidationError("A fixed departure with this code already exists.")
        return value

    def clean(self):
        cleaned = super().clean()
        departure = cleaned.get("departure_date")
        returns = cleaned.get("return_date")
        total = cleaned.get("total_seats")
        booked = cleaned.get("booked_seats")
        if departure and departure < timezone.localdate():
            self.add_error("departure_date", "A fixed departure cannot start in the past.")
        if departure and returns and returns < departure:
            self.add_error("return_date", "Return date cannot be before departure.")
        if total is not None and total < 1:
            self.add_error("total_seats", "Total seats must be at least one.")
        if booked is not None and total is not None and booked > total:
            self.add_error("booked_seats", "Booked seats cannot exceed total seats.")
        return cleaned


class GroupTourForm(forms.ModelForm):
    class Meta:
        model = GroupTour
        fields = ["reference", "fixed_departure", "tour_leader", "notes", "status"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        used_departure_ids = GroupTour.objects.values("fixed_departure_id")
        self.fields["fixed_departure"].queryset = FixedDeparture.objects.exclude(
            pk__in=used_departure_ids
        ).select_related("package")

    def clean_reference(self):
        value = " ".join(self.cleaned_data["reference"].split()).upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", value):
            raise forms.ValidationError("Use letters, numbers, hyphen or underscore.")
        if (
            GroupTour.objects.filter(reference__iexact=value)
            .exclude(fixed_departure_id=getattr(self.instance, "fixed_departure_id", None))
            .exists()
        ):
            raise forms.ValidationError("A group tour with this reference already exists.")
        return value


class ItineraryRevisionForm(forms.Form):
    title = forms.CharField(max_length=160)
    notes = forms.CharField(required=False, max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))

    def clean_title(self):
        return " ".join(self.cleaned_data["title"].split())


class ItineraryDayForm(forms.Form):
    day_number = forms.IntegerField(min_value=1, max_value=999)
    date = forms.DateField(required=False, widget=DateInput())
    title = forms.CharField(max_length=160)
    destination = forms.CharField(required=False, max_length=120)
    activities = forms.CharField(required=False, max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    hotel = forms.CharField(required=False, max_length=160)
    meals = forms.CharField(required=False, max_length=200)
    transfer = forms.CharField(required=False, max_length=200)
    notes = forms.CharField(required=False, max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))

    def clean_title(self):
        return " ".join(self.cleaned_data["title"].split())


class QuotationForm(forms.Form):
    currency = forms.ChoiceField(choices=Currency.choices, initial=Currency.INR)
    valid_until = forms.DateField(widget=DateInput())
    subtotal = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"))
    discount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"), initial=Decimal("0"))
    tax = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"), initial=Decimal("0"))
    grand_total = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"))
    inclusions = forms.CharField(required=False, max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    exclusions = forms.CharField(required=False, max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    terms = forms.CharField(required=False, max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        cleaned = super().clean()
        subtotal = cleaned.get("subtotal")
        discount = cleaned.get("discount")
        tax = cleaned.get("tax")
        grand_total = cleaned.get("grand_total")
        valid_until = cleaned.get("valid_until")
        if valid_until and valid_until < timezone.localdate():
            self.add_error("valid_until", "Validity date cannot be in the past.")
        if None not in (subtotal, discount, tax, grand_total):
            if discount > subtotal:
                self.add_error("discount", "Discount cannot exceed subtotal.")
            expected = (subtotal - discount) + tax
            if grand_total != expected:
                self.add_error(
                    "grand_total",
                    f"Grand total must equal subtotal minus discount plus tax (expected ₹{expected}).",
                )
        return cleaned


class QuotationRevisionForm(forms.Form):
    currency = forms.ChoiceField(choices=Currency.choices, initial=Currency.INR)
    valid_until = forms.DateField(widget=DateInput())

    def clean_valid_until(self):
        value = self.cleaned_data["valid_until"]
        if value < timezone.localdate():
            raise forms.ValidationError("New revision validity cannot be in the past.")
        return value


class TravelEnquiryForm(forms.ModelForm):
    class Meta:
        model = TravelEnquiry
        fields = [
            "destination",
            "package",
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
            "package": forms.Select(),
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
        package_queryset = TravelPackage.objects.filter(is_active=True).select_related("destination")
        if getattr(self.instance, "package_id", None):
            package_queryset = TravelPackage.objects.filter(
                models.Q(is_active=True) | models.Q(pk=self.instance.package_id)
            ).select_related("destination")
        self.fields["package"].queryset = package_queryset
        self.fields["package"].required = False
        limit_number(self.fields["travellers"], min_value=1, max_value=999)
        money_field(self.fields["budget"])
        self._stored = (self.instance.travel_start, self.instance.travel_end) if self.instance.pk else (None, None)

    def clean_destination(self):
        return " ".join(self.cleaned_data["destination"].split())

    def clean(self):
        cleaned = super().clean()
        destination = cleaned.get("destination")
        package = cleaned.get("package")
        if package is not None and package.destination and destination:
            if package.destination.name.lower() not in destination.lower():
                self.add_error("package", "The package destination must match the enquiry destination.")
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
        if self.lead_created and value < timezone.localtime(self.lead_created).date():
            raise forms.ValidationError("The quote date cannot be before the enquiry was created.")
        return value


class BookingForm(forms.Form):
    """Confirm Booking: agreed package amount + trip dates + reference (auto if blank)."""

    reference = forms.CharField(
        label="Booking reference",
        max_length=40,
        required=False,
        help_text="Leave empty to generate one automatically.",
    )
    amount = forms.DecimalField(label="Agreed package amount (₹)", max_digits=12, decimal_places=2)
    trip_start = forms.DateField(label="Trip start", widget=DateInput())
    trip_end = forms.DateField(label="Trip end", widget=DateInput())
    travellers = forms.IntegerField(label="Travellers")
    won_on = forms.DateField(label="Booking date", widget=DateInput())
    notes = forms.CharField(label="Notes", required=False, max_length=1000, widget=forms.Textarea(attrs={"rows": 2}))
    lead_version = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, lead=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.lead = lead
        money_field(self.fields["amount"], min_value=Decimal("0.01"))
        limit_number(self.fields["travellers"], min_value=1, max_value=999)
        if not self.is_bound:
            self.initial.setdefault("won_on", timezone.localdate())
            if lead is not None:
                self.initial["lead_version"] = lead.updated_at.isoformat()
                travel = getattr(lead, "travel", None)
                if travel is not None:
                    if travel.quoted_amount and travel.quote_currency == "INR":
                        self.initial.setdefault("amount", travel.quoted_amount)
                    self.initial.setdefault("trip_start", travel.travel_start)
                    self.initial.setdefault("trip_end", travel.travel_end)
                    self.initial.setdefault("travellers", travel.travellers)
                invoice = getattr(lead, "travel_invoice", None)
                if invoice is not None:
                    self.initial["amount"] = invoice.total

    def clean_reference(self):
        value = " ".join(self.cleaned_data.get("reference", "").split()).upper()
        if re.fullmatch(r"TRV\d{4}-\d+", value):
            raise forms.ValidationError("References starting with TRV are generated automatically. Leave it empty.")
        if value:
            from .models import TravelBooking

            if TravelBooking.objects.filter(reference__iexact=value).exists():
                raise forms.ValidationError("Another booking already uses this reference.")
        return value

    def clean_amount(self):
        value = self.cleaned_data["amount"]
        if value <= 0:
            raise forms.ValidationError("Amount must be more than zero.")
        return value.quantize(Decimal("0.01"))

    def clean_won_on(self):
        value = self.cleaned_data["won_on"]
        if value > timezone.localdate():
            raise forms.ValidationError("The booking date cannot be in the future.")
        if self.lead is not None and value < timezone.localtime(self.lead.created_at).date():
            raise forms.ValidationError("The booking date cannot be before the enquiry was created.")
        return value

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("trip_start"), cleaned.get("trip_end")
        if start and end and end < start:
            self.add_error("trip_end", "Trip end cannot be before the trip start.")
        if start and start < timezone.localdate():
            self.add_error("trip_start", "A new booking cannot start in the past.")
        limit = timezone.localdate() + dt.timedelta(days=365 * MAX_YEARS_AHEAD)
        for name in ("trip_start", "trip_end"):
            if cleaned.get(name) and cleaned[name] > limit:
                self.add_error(name, f"Date must be within {MAX_YEARS_AHEAD} years.")
        return cleaned


class HotelReservationForm(forms.ModelForm):
    class Meta:
        model = HotelReservation
        fields = [
            "hotel_name",
            "supplier",
            "location",
            "room_category",
            "rooms",
            "occupants",
            "check_in",
            "check_out",
            "meals",
            "reference_number",
            "status",
            "confirmation_basis",
        ]
        widgets = {"check_in": DateInput(), "check_out": DateInput()}
        labels = {
            "hotel_name": "Hotel / vendor",
            "reference_number": "Hotel / supplier reference number",
            "confirmation_basis": "Confirmation basis",
        }
        help_texts = {
            "confirmation_basis": (
                "Choose supplier confirmed only when the hotel or supplier actually confirmed it. "
                "The CRM does not check availability."
            )
        }

    def __init__(self, *args, booking, **kwargs):
        super().__init__(*args, **kwargs)
        self.booking = booking
        self.fields["supplier"].queryset = reservation_suppliers(TravelSupplier.Type.HOTEL, self.instance.supplier_id)
        limit_number(self.fields["rooms"], min_value=1, max_value=999)
        limit_number(self.fields["occupants"], min_value=1, max_value=999)

    def clean_hotel_name(self):
        return " ".join(self.cleaned_data["hotel_name"].split())

    def clean_location(self):
        return " ".join(self.cleaned_data["location"].split())

    def clean_reference_number(self):
        return " ".join(self.cleaned_data.get("reference_number", "").split())

    def clean(self):
        cleaned = super().clean()
        check_in, check_out = cleaned.get("check_in"), cleaned.get("check_out")
        occupants, rooms = cleaned.get("occupants"), cleaned.get("rooms")
        status = cleaned.get("status")
        basis = cleaned.get("confirmation_basis")

        if check_in and check_out and check_out <= check_in:
            self.add_error("check_out", "Check-out must be after check-in.")
        if check_in and check_in < self.booking.trip_start:
            self.add_error("check_in", "Check-in cannot be before the booked trip starts.")
        if check_out and check_out > self.booking.trip_end:
            self.add_error("check_out", "Check-out cannot be after the booked trip ends.")
        if occupants and occupants > self.booking.travellers:
            self.add_error("occupants", "Occupants cannot exceed the booking's traveller count.")
        if occupants and rooms and rooms > occupants:
            self.add_error("rooms", "Rooms cannot exceed the number of occupants.")
        if basis == HotelReservation.ConfirmationBasis.SUPPLIER_CONFIRMED:
            if status not in (
                HotelReservation.Status.CONFIRMED,
                HotelReservation.Status.CANCELLED,
                HotelReservation.Status.COMPLETED,
            ):
                self.add_error("confirmation_basis", "Supplier confirmation can only be recorded for a confirmed stay.")
            if not cleaned.get("reference_number"):
                self.add_error("reference_number", "Enter the supplier's confirmation reference.")
        return cleaned
