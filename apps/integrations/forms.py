"""Public-facing forms. Unlike every other form in this project, the person filling this one
in is not logged in and is not a trusted staff member, so validation here also has to stand in
for the duplicate/spam checks a human would otherwise apply."""

from __future__ import annotations

from decimal import Decimal

from django import forms

from apps.customers.phone import normalize_phone

from .providers.razorpay import is_valid_payment_link_id, is_valid_payment_url


class WebsiteEnquiryForm(forms.Form):
    """Fields a travel business's own website would collect on an enquiry form.

    ``website`` is a honeypot: a real visitor never sees or fills it (hidden by CSS on the
    business's site), so a non-empty value means an automated submission.
    """

    name = forms.CharField(max_length=150)
    phone = forms.CharField(max_length=20)
    email = forms.EmailField(required=False)
    destination = forms.CharField(max_length=120, required=False)
    travel_start = forms.DateField(required=False)
    travel_end = forms.DateField(required=False)
    travellers = forms.IntegerField(required=False, min_value=1, max_value=999)
    budget = forms.DecimalField(required=False, max_digits=12, decimal_places=2, min_value=Decimal("0"))
    message = forms.CharField(required=False, max_length=1000, widget=forms.Textarea)
    website = forms.CharField(
        required=False,
        max_length=200,
        label="",
        widget=forms.TextInput(attrs={"class": "hp", "tabindex": "-1", "autocomplete": "off"}),
    )  # honeypot

    def clean_website(self):
        value = self.cleaned_data.get("website", "")
        if value:
            raise forms.ValidationError("Spam detected.")  # message is never shown (see the view)
        return value

    def clean_phone(self):
        phone = self.cleaned_data["phone"]
        return normalize_phone(phone) if phone else ""

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("travel_start"), cleaned.get("travel_end")
        if start and end and end < start:
            self.add_error("travel_end", "Travel end date can't be before the start date.")
        return cleaned


class InboundEnquiryForm(WebsiteEnquiryForm):
    phone = forms.CharField(max_length=20, required=False)

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("phone") and not cleaned.get("email"):
            raise forms.ValidationError("A phone number or email address is required.")
        return cleaned


class RazorpayPaymentLinkForm(forms.Form):
    amount = forms.DecimalField(
        label="Payment amount (₹)",
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )


class RazorpayAttachLinkForm(forms.Form):
    payment_link_id = forms.CharField(label="Razorpay payment-link ID", max_length=120)
    short_url = forms.URLField(label="Hosted payment URL", max_length=500, assume_scheme="https")
    amount_verified = forms.BooleanField(
        label="I verified in Razorpay that this link is for the exact queued amount in INR.",
        required=True,
    )

    def clean_payment_link_id(self):
        value = self.cleaned_data["payment_link_id"].strip()
        if not is_valid_payment_link_id(value):
            raise forms.ValidationError("Enter a valid Razorpay payment-link ID.")
        return value

    def clean_short_url(self):
        value = self.cleaned_data["short_url"]
        if not is_valid_payment_url(value):
            raise forms.ValidationError("Use the HTTPS payment URL from rzp.io.")
        return value
