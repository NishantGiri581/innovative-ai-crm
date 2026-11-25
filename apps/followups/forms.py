import datetime as dt

from django import forms
from django.utils import timezone

from .models import Channel, Outcome

MAX_DAYS_AHEAD = 366
PAST_GRACE = dt.timedelta(minutes=5)
DT_FORMAT = "%Y-%m-%dT%H:%M"


class DateTimeLocalInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, **kwargs):
        super().__init__(format=DT_FORMAT, **kwargs)


def default_due():
    """Tomorrow 11:00 local time — a sensible default for reception staff."""
    tomorrow = timezone.localtime() + dt.timedelta(days=1)
    return tomorrow.replace(hour=11, minute=0, second=0, microsecond=0)


def validate_due(value):
    now = timezone.now()
    if value < now - PAST_GRACE:
        raise forms.ValidationError("Choose a time in the future.")
    if value > now + dt.timedelta(days=MAX_DAYS_AHEAD):
        raise forms.ValidationError("Follow-ups can be scheduled up to one year ahead.")
    return value


def _due_field(required=True, label="Follow-up on"):
    return forms.DateTimeField(
        label=label,
        required=required,
        input_formats=[DT_FORMAT, "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"],
        widget=DateTimeLocalInput(),
    )


class VersionedForm(forms.Form):
    """Carries the enquiry's ``updated_at`` from page render time (see services.check_version)."""

    lead_version = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, lead=None, **kwargs):
        super().__init__(*args, **kwargs)
        if lead is not None and not self.is_bound:
            self.initial["lead_version"] = lead.updated_at.isoformat()


class ScheduleForm(VersionedForm):
    due_at = _due_field()
    channel = forms.ChoiceField(label="How", choices=Channel.choices, initial=Channel.CALL)
    purpose = forms.CharField(
        label="Purpose",
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g. Share quote"}),
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "sched_%s")  # unique ids next to ContactForm on the lead page
        super().__init__(*args, **kwargs)
        if not self.is_bound and "due_at" not in self.initial:
            self.initial["due_at"] = default_due()

    def clean_due_at(self):
        return validate_due(self.cleaned_data["due_at"])


class OptionalScheduleForm(ScheduleForm):
    """Used on the new-enquiry page: leave the date empty to skip scheduling."""

    due_at = _due_field(required=False, label="Next follow-up (optional)")

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "id_%s")
        super().__init__(*args, **kwargs)
        del self.fields["lead_version"]
        self.initial.pop("due_at", None)
        self.fields["channel"].required = False

    def clean_due_at(self):
        value = self.cleaned_data.get("due_at")
        return validate_due(value) if value else None

    def clean_channel(self):
        return self.cleaned_data.get("channel") or Channel.CALL


class ContactForm(VersionedForm):
    """Record a call / visit / message and optionally set the next follow-up in one step."""

    channel = forms.ChoiceField(label="How did you contact them?", choices=Channel.choices, initial=Channel.CALL)
    outcome = forms.ChoiceField(label="Result", choices=[("", "— choose —"), *Outcome.choices])
    notes = forms.CharField(
        label="Notes",
        max_length=2000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "What did the customer say?"}),
    )
    next_due_at = _due_field(required=False, label="Next follow-up")
    next_channel = forms.ChoiceField(label="Next follow-up by", choices=Channel.choices, initial=Channel.CALL)
    # The pending follow-up the page was showing ("none" if none). Makes double submits safe.
    pending_id = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, allow_next=True, pending=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial["pending_id"] = str(pending.pk) if pending else "none"
        if not allow_next:
            del self.fields["next_due_at"]
            del self.fields["next_channel"]
        elif not self.is_bound:
            self.initial.setdefault("next_due_at", default_due())

    def clean_notes(self):
        return self.cleaned_data.get("notes", "").strip()

    def clean_next_due_at(self):
        value = self.cleaned_data.get("next_due_at")
        return validate_due(value) if value else None
