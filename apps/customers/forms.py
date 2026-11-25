from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.accounts.permissions import assignable_staff, is_manager, is_owner, visible_branches

from .models import Customer
from .phone import normalize_phone

User = get_user_model()


def can_reassign(user) -> bool:
    """Owners and managers choose branch and assignee; sales staff own what they create."""
    return is_owner(user) or is_manager(user)


class CustomerForm(forms.ModelForm):
    confirm_duplicate = forms.BooleanField(
        required=False, label="I checked the matches above — this is a different person. Save anyway."
    )
    creation_token = forms.UUIDField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Customer
        fields = ["name", "phone", "alt_phone", "email", "city", "address", "notes", "branch", "assigned_to"]
        widgets = {
            "phone": forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "off", "placeholder": "98765 43210"}),
            "alt_phone": forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "off"}),
            "address": forms.Textarea(attrs={"rows": 2}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {"assigned_to": "Assigned staff"}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["phone"].help_text = "Indian mobile or landline. Use + and country code for other countries."
        editing = self.instance.pk is not None

        if editing and not can_reassign(user):
            del self.fields["branch"]
            del self.fields["assigned_to"]
        else:
            visible = visible_branches(user)
            branches = visible.filter(Q(is_active=True) | Q(pk=self.instance.branch_id or 0))
            self.fields["branch"].queryset = branches
            if len(branches) == 1 and not editing:
                self.fields["branch"].initial = branches[0].pk
            if can_reassign(user):
                staff = assignable_staff(user).values("pk")
                current = self.instance.assigned_to_id or 0
                # Keep the current assignee selectable even if they were since deactivated.
                self.fields["assigned_to"].queryset = User.objects.filter(Q(pk__in=staff) | Q(pk=current)).order_by(
                    "first_name", "username"
                )
                self.fields["assigned_to"].label_from_instance = lambda u: f"{u} ({u.get_role_display()})"
            else:
                del self.fields["assigned_to"]

        self.fields["confirm_duplicate"].widget = forms.HiddenInput()

    def enable_duplicate_confirmation(self):
        self.fields["confirm_duplicate"].widget = forms.CheckboxInput()

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_phone(self):
        return normalize_phone(self.cleaned_data["phone"])

    def clean_alt_phone(self):
        value = self.cleaned_data.get("alt_phone", "")
        return normalize_phone(value) if value.strip() else ""

    def clean_email(self):
        return self.cleaned_data.get("email", "").strip().lower()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("phone") and cleaned.get("phone") == cleaned.get("alt_phone"):
            self.add_error("alt_phone", "Alternate phone is the same as the main phone.")
        branch = cleaned.get("branch")
        assignee = cleaned.get("assigned_to")
        if branch and assignee and not assignee.is_owner and not assignee.branches.filter(pk=branch.pk).exists():
            self.add_error("assigned_to", ValidationError(f"{assignee} does not work in {branch}."))
        if branch and "assigned_to" not in self.fields and not self.instance.pk:
            if not self.user.branches.filter(pk=branch.pk).exists():
                self.add_error("branch", "Choose one of your branches.")
        return cleaned

    def phones(self):
        return [self.cleaned_data.get("phone"), self.cleaned_data.get("alt_phone")]


class MergeForm(forms.Form):
    primary = forms.IntegerField(widget=forms.HiddenInput)
    duplicate = forms.IntegerField(widget=forms.HiddenInput)
