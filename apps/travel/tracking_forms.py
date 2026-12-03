from pathlib import PurePath

from django import forms
from django.utils import timezone

from .models import Currency, CustomerTravelDocument, TravelInsurance, VisaApplication
from .tracking_security import MAX_FILE_BYTES

DATE_INPUT = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class TrackingForm(forms.ModelForm):
    version = forms.CharField(required=False, widget=forms.HiddenInput)
    identifier_field = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["version"] = self.instance.updated_at.isoformat()
            self.fields[self.identifier_field].required = False
            self.fields[self.identifier_field].help_text = "Leave blank to keep the recorded number."


class VisaForm(TrackingForm):
    identifier_field = "passport_number"
    passport_number = forms.RegexField(
        r"\A[A-Za-z0-9-]+\Z", max_length=40, widget=forms.PasswordInput, label="Passport number"
    )

    class Meta:
        model = VisaApplication
        fields = (
            "applicant",
            "passport_number",
            "passport_expires_on",
            "visa_type",
            "destination",
            "submitted_on",
            "appointment_on",
            "appointment_completed",
            "expires_on",
            "status",
        )
        widgets = dict.fromkeys(("passport_expires_on", "submitted_on", "appointment_on", "expires_on"), DATE_INPUT)

    def clean(self):
        data = super().clean()
        submitted, appointment, expiry = (data.get(k) for k in ("submitted_on", "appointment_on", "expires_on"))
        status = data.get("status")
        if status in {VisaApplication.Status.SUBMITTED, VisaApplication.Status.ISSUED, VisaApplication.Status.REFUSED}:
            if not submitted:
                self.add_error("submitted_on", "Enter the submission date.")
        if submitted and submitted > timezone.localdate():
            self.add_error("submitted_on", "Submission cannot be in the future.")
        if data.get("appointment_completed") and (not appointment or appointment > timezone.localdate()):
            self.add_error("appointment_completed", "Use a past or current appointment date when marking it complete.")
        if status == VisaApplication.Status.ISSUED and not expiry:
            self.add_error("expires_on", "Enter the issued visa's expiry date.")
        if expiry and any(date and date > expiry for date in (submitted, appointment)):
            self.add_error("expires_on", "Expiry cannot precede submission or the appointment.")
        return data


class InsuranceForm(TrackingForm):
    identifier_field = "policy_number"
    policy_number = forms.RegexField(r"\A[A-Za-z0-9 /._-]+\Z", max_length=80, widget=forms.PasswordInput)
    currency = forms.ChoiceField(choices=Currency.choices)

    class Meta:
        model = TravelInsurance
        fields = ("provider", "policy_number", "coverage", "premium", "currency", "starts_on", "expires_on", "status")
        widgets = dict.fromkeys(("starts_on", "expires_on"), DATE_INPUT)

    def clean(self):
        data = super().clean()
        start, end = data.get("starts_on"), data.get("expires_on")
        if data.get("status") == TravelInsurance.Status.ACTIVE:
            if not start:
                self.add_error("starts_on", "Enter the coverage start date.")
            if not end:
                self.add_error("expires_on", "Enter the coverage expiry date.")
        if start and end and end < start:
            self.add_error("expires_on", "Expiry cannot precede the coverage start date.")
        return data


class ConsentForm(forms.Form):
    action = forms.ChoiceField(choices=[("grant", "Grant"), ("revoke", "Revoke")])
    confirmed = forms.BooleanField(required=False)

    def clean(self):
        data = super().clean()
        if data.get("action") == "grant" and not data.get("confirmed"):
            self.add_error("confirmed", "Confirm the customer's consent before recording it.")
        return data


class DocumentForm(forms.ModelForm):
    reference = forms.RegexField(
        r"\A[A-Za-z0-9][A-Za-z0-9._-]*\Z",
        max_length=120,
        required=False,
        widget=forms.PasswordInput,
        help_text="Optional internal reference ID. Use letters, digits, dots, underscores or hyphens. "
        "Keep access tokens and credentials out of this field.",
    )
    file = forms.FileField(
        required=False,
        help_text="PDF, PNG or JPEG, up to 4 MiB.",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}),
    )
    signatures = {
        ".pdf": ("application/pdf", b"%PDF-"),
        ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
        ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
        ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    }

    class Meta:
        model = CustomerTravelDocument
        fields = ("kind", "reference", "file", "expires_on")
        widgets = {"expires_on": DATE_INPUT}

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload is None:
            return None
        if upload.size > MAX_FILE_BYTES:
            raise forms.ValidationError("Choose a file no larger than 4 MiB.")
        extension = PurePath(upload.name).suffix.lower()
        signature = self.signatures.get(extension)
        if not signature or upload.content_type != signature[0] or upload.read(len(signature[1])) != signature[1]:
            raise forms.ValidationError("Choose a PDF, PNG or JPEG whose contents match the file type.")
        upload.seek(0)
        self.instance.file_extension = "jpg" if extension == ".jpeg" else extension[1:]
        return upload

    def clean(self):
        data = super().clean()
        if not self.errors and not (data.get("reference") or data.get("file")):
            self.add_error("file", "Provide a file or an internal reference.")
        if len(self.files.getlist("file")) > 1:
            self.add_error("file", "Upload one file at a time.")
        return data
