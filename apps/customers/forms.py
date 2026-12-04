from django import forms

from apps.accounts.assignment import AssignmentFieldsMixin, can_reassign

from .models import Customer
from .phone import normalize_phone

__all__ = ["CustomerForm", "MergeForm", "can_reassign"]


class CustomerForm(AssignmentFieldsMixin, forms.ModelForm):
    confirm_duplicate = forms.BooleanField(
        required=False, label="I checked the matches above — this is a different person. Save anyway."
    )
    creation_token = forms.UUIDField(required=False, widget=forms.HiddenInput)
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Customer
        fields = ["name", "phone", "alt_phone", "email", "city", "address", "notes", "branch", "assigned_to"]
        widgets = {
            "phone": forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "off", "placeholder": "98765 43210"}),
            "alt_phone": forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "off"}),
            "address": forms.Textarea(attrs={"rows": 2}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, user, allow_email_only=False, **kwargs):
        super().__init__(*args, **kwargs)
        if allow_email_only or (self.instance.pk and not self.instance.phone and self.instance.email):
            self.fields["phone"].required = False
        self.fields["phone"].help_text = "Indian mobile or landline. Use + and country code for other countries."
        self.setup_assignment(user)
        if self.instance.pk and not self.is_bound:
            self.initial["version"] = self.instance.updated_at.isoformat()
        self.fields["confirm_duplicate"].widget = forms.HiddenInput()

    def enable_duplicate_confirmation(self):
        self.fields["confirm_duplicate"].widget = forms.CheckboxInput()

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_phone(self):
        value = self.cleaned_data["phone"]
        return normalize_phone(value) if value else ""

    def clean_alt_phone(self):
        value = self.cleaned_data.get("alt_phone", "")
        return normalize_phone(value) if value.strip() else ""

    def clean_email(self):
        return self.cleaned_data.get("email", "").strip().lower()

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("phone") and not cleaned.get("email") and "phone" not in self.errors:
            self.add_error("phone", "Enter a phone number or email address.")
        if cleaned.get("phone") and cleaned.get("phone") == cleaned.get("alt_phone"):
            self.add_error("alt_phone", "Alternate phone is the same as the main phone.")
        self.validate_assignment(cleaned)
        return cleaned

    def phones(self):
        return [self.cleaned_data.get("phone"), self.cleaned_data.get("alt_phone")]


class MergeForm(forms.Form):
    primary = forms.IntegerField(widget=forms.HiddenInput)
    duplicate = forms.IntegerField(widget=forms.HiddenInput)
