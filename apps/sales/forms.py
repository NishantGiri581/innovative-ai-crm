from decimal import Decimal

from django import forms
from django.utils import timezone

from apps.leads.forms import money_field
from apps.travel.forms import DateInput

from .models import LostReason, Payment


def _not_future(value):
    if value > timezone.localdate():
        raise forms.ValidationError("This date cannot be in the future.")
    return value


def _not_before(value, earliest, what="the enquiry was created"):
    if earliest and value < earliest:
        raise forms.ValidationError(f"This date cannot be before {what} ({earliest:%d %b %Y}).")
    return value


class CloseWonForm(forms.Form):
    amount = forms.DecimalField(label="Sale amount (₹)", max_digits=12, decimal_places=2)
    won_on = forms.DateField(label="Sale date", widget=DateInput())
    notes = forms.CharField(label="Notes", required=False, max_length=1000, widget=forms.Textarea(attrs={"rows": 2}))
    lead_version = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, lead=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.lead = lead
        money_field(self.fields["amount"], min_value=Decimal("0.01"))
        if not self.is_bound:
            self.initial.setdefault("won_on", timezone.localdate())
            if lead is not None:
                self.initial["lead_version"] = lead.updated_at.isoformat()
                if lead.expected_value:
                    self.initial.setdefault("amount", lead.expected_value)

    def clean_amount(self):
        value = self.cleaned_data["amount"]
        if value <= 0:
            raise forms.ValidationError("Amount must be more than zero.")
        return value.quantize(Decimal("0.01"))

    def clean_won_on(self):
        value = _not_future(self.cleaned_data["won_on"])
        if self.lead is not None:
            _not_before(value, timezone.localtime(self.lead.created_at).date())
        return value


class CloseLostForm(forms.Form):
    reason = forms.ChoiceField(label="Why was it lost?", choices=[("", "— choose —"), *LostReason.choices])
    notes = forms.CharField(label="Notes", required=False, max_length=1000, widget=forms.Textarea(attrs={"rows": 2}))
    lead_version = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, lead=None, **kwargs):
        kwargs.setdefault("auto_id", "lost_%s")
        super().__init__(*args, **kwargs)
        if lead is not None and not self.is_bound:
            self.initial["lead_version"] = lead.updated_at.isoformat()


class PaymentForm(forms.ModelForm):
    creation_token = forms.UUIDField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Payment
        fields = ["amount", "received_on", "method", "reference", "note"]
        widgets = {"received_on": DateInput()}
        labels = {"amount": "Amount received (₹)", "received_on": "Received on"}

    def __init__(self, *args, deal=None, **kwargs):
        kwargs.setdefault("auto_id", "pay_%s")
        super().__init__(*args, **kwargs)
        self.deal = deal
        money_field(self.fields["amount"], min_value=Decimal("0.01"))
        if not self.is_bound:
            self.initial.setdefault("received_on", timezone.localdate())

    def clean_amount(self):
        value = self.cleaned_data["amount"]
        if value <= 0:
            raise forms.ValidationError("Amount must be more than zero.")
        return value.quantize(Decimal("0.01"))

    def clean_received_on(self):
        value = _not_future(self.cleaned_data["received_on"])
        if self.deal is not None:
            created = timezone.localtime(self.deal.lead.created_at).date()
            _not_before(value, created)
        return value

    def clean_reference(self):
        reference = self.cleaned_data.get("reference", "").strip()
        if reference.lower().startswith("razorpay:"):
            raise forms.ValidationError("Razorpay capture references are recorded by the provider ledger.")
        return reference


class ReasonForm(forms.Form):
    reason = forms.CharField(label="Reason", max_length=200)

    def clean_reason(self):
        value = self.cleaned_data["reason"].strip()
        if not value:
            raise forms.ValidationError("Please give a reason.")
        return value


class AmountCorrectionForm(forms.Form):
    amount = forms.DecimalField(label="Correct amount (₹)", max_digits=12, decimal_places=2)
    reason = forms.CharField(label="Reason", max_length=200)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "amt_%s")
        super().__init__(*args, **kwargs)
        money_field(self.fields["amount"], min_value=Decimal("0.01"))

    def clean_amount(self):
        value = self.cleaned_data["amount"]
        if value <= 0:
            raise forms.ValidationError("Amount must be more than zero.")
        return value.quantize(Decimal("0.01"))

    def clean_reason(self):
        value = self.cleaned_data["reason"].strip()
        if not value:
            raise forms.ValidationError("Please give a reason.")
        return value
