from django import forms
from django.contrib.auth import get_user_model
from django.core.validators import MaxValueValidator, MinValueValidator

from apps.accounts.assignment import AssignmentFieldsMixin, can_reassign
from apps.accounts.permissions import assignable_staff

from .models import Lead, Stage

MONEY_MAX = 9_99_99_99_999  # fits DecimalField(max_digits=12, decimal_places=2)


def limit_number(field, *, min_value=None, max_value=None, step=None):
    """Add server-side bounds (validators) and matching HTML attributes to a number field."""
    if min_value is not None:
        field.validators.append(MinValueValidator(min_value))
        field.widget.attrs["min"] = str(min_value)
    if max_value is not None:
        field.validators.append(MaxValueValidator(max_value))
        field.widget.attrs["max"] = str(max_value)
    if step:
        field.widget.attrs.update({"step": step, "inputmode": "decimal"})


def money_field(field, *, min_value=0):
    limit_number(field, min_value=min_value, max_value=MONEY_MAX, step="0.01")


class LeadForm(AssignmentFieldsMixin, forms.ModelForm):
    """Create an enquiry for a known customer."""

    creation_token = forms.UUIDField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Lead
        fields = ["source", "requirement", "expected_value", "branch", "assigned_to"]
        labels = {"expected_value": "Expected value (₹)"}
        widgets = {"requirement": forms.TextInput(attrs={"placeholder": "e.g. iPhone 16, 128 GB"})}

    def __init__(self, *args, user, customer=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_assignment(user, default_branch_id=customer.branch_id if customer else None)
        money_field(self.fields["expected_value"])

    def clean(self):
        return self.validate_assignment(super().clean())


class LeadEditForm(forms.ModelForm):
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Lead
        fields = ["source", "requirement", "expected_value"]
        labels = {"expected_value": "Expected value (₹)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial["version"] = self.instance.updated_at.isoformat()
        money_field(self.fields["expected_value"])


class StageMoveForm(forms.Form):
    stage = forms.ModelChoiceField(queryset=Stage.objects.none(), label="Move to stage", empty_label=None)

    def __init__(self, *args, lead, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stage"].queryset = lead.pipeline.stages.filter(kind=Stage.Kind.OPEN, is_active=True)
        self.fields["stage"].initial = lead.stage_id


class NoteForm(forms.Form):
    body = forms.CharField(
        label="Add a note",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "What happened? What did the customer say?"}),
    )

    def clean_body(self):
        body = self.cleaned_data["body"].strip()
        if not body:
            raise forms.ValidationError("Write something before saving.")
        return body


class ReassignForm(AssignmentFieldsMixin, forms.ModelForm):
    """Owner/manager only. Build with ``for_lead`` — it binds an unsaved copy of the lead, so the
    real row is only changed by services.reassign_lead under a row lock."""

    class Meta:
        model = Lead
        fields = ["branch", "assigned_to"]

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_reassign(user):
            raise PermissionError("Only owners and managers can reassign.")
        self.setup_assignment(user)

    @classmethod
    def for_lead(cls, lead, *, user, data=None):
        copy = Lead(branch_id=lead.branch_id, assigned_to_id=lead.assigned_to_id)
        return cls(data, instance=copy, user=user)

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("assigned_to"):
            self.add_error("assigned_to", "Choose a staff member.")
        return self.validate_assignment(cleaned)


class BulkReassignForm(forms.Form):
    assigned_to = forms.ModelChoiceField(queryset=get_user_model().objects.none(), label="Assign selected to")

    def __init__(self, *args, user, branch, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_to"].queryset = assignable_staff(user, branch)
