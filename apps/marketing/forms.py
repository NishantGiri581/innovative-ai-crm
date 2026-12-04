from django import forms
from django.core.exceptions import ValidationError

from apps.leads.models import Lead
from apps.organizations.models import Branch

from .models import Campaign, Channel, WorkflowPolicy
from .services import normalize_code


class CampaignForm(forms.ModelForm):
    class Meta:
        model = Campaign
        fields = ["branch", "code", "name", "cost"]
        labels = {"cost": "Recorded campaign spend (INR)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            for key in ("branch", "code"):
                self.fields[key].disabled = True
        else:
            self.fields["branch"].queryset = Branch.objects.filter(is_active=True)

    def clean_code(self):
        return normalize_code(self.cleaned_data["code"])


class SegmentationForm(forms.Form):
    channel = forms.ChoiceField(choices=Channel.choices, initial=Channel.EMAIL)
    source = forms.ChoiceField(choices=[("", "All sources"), *Lead.Source.choices], required=False)
    lead_status = forms.ChoiceField(choices=[("", "All enquiry statuses"), *Lead.Status.choices], required=False)
    minimum_score = forms.IntegerField(min_value=0, max_value=100, required=False)
    city = forms.CharField(max_length=80, required=False)


class ConsentForm(forms.Form):
    channel = forms.ChoiceField(choices=Channel.choices)
    action = forms.ChoiceField(
        choices=[
            ("grant", "Record explicit opt-in"),
            ("revoke", "Suppress this address"),
            ("reinstate", "Reinstate after verified fresh opt-in"),
        ],
    )
    evidence = forms.CharField(max_length=300, help_text="Record how the customer communicated their choice.")

    def __init__(self, *args, allow_reinstate=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not allow_reinstate:
            self.fields["action"].choices = self.fields["action"].choices[:2]


class AttributionForm(forms.Form):
    campaign_code = forms.CharField(max_length=200, required=False)
    referral = forms.CharField(max_length=200, required=False)

    def clean(self):
        data = super().clean()
        if not any(data.get(key) for key in ("campaign_code", "referral")):
            raise ValidationError("Enter a campaign code or a referral.")
        return data


class PolicyForm(forms.ModelForm):
    class Meta:
        model = WorkflowPolicy
        fields = ["enabled", "first_response_minutes"]


class DraftForm(forms.Form):
    text = forms.CharField(max_length=4000, widget=forms.Textarea(attrs={"rows": 5}))


class DraftApprovalForm(forms.Form):
    approved = forms.BooleanField(label="I reviewed this exact wording and approve it for internal use.")
