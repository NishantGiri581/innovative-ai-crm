import datetime as dt

from django import forms
from django.utils import timezone

from apps.accounts.permissions import assignable_staff, visible_branches
from apps.travel.forms import DateInput

MAX_RANGE_DAYS = 366


class ReportFilterForm(forms.Form):
    """Date range (bounded), branch and staff filters, all limited to the user's scope."""

    date_from = forms.DateField(label="From", required=False, widget=DateInput())
    date_to = forms.DateField(label="To", required=False, widget=DateInput())
    branch = forms.ModelChoiceField(label="Branch", queryset=None, required=False, empty_label="All branches")
    staff = forms.ModelChoiceField(label="Staff", queryset=None, required=False, empty_label="Everyone")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = visible_branches(user).order_by("name")
        self.fields["staff"].queryset = assignable_staff(user).order_by("first_name", "username")

    def clean(self):
        cleaned = super().clean()
        today = timezone.localdate()
        end = cleaned.get("date_to") or today
        start = cleaned.get("date_from") or end.replace(day=1)
        if start > end:
            self.add_error("date_from", "The start date must be before the end date.")
        elif (end - start).days >= MAX_RANGE_DAYS:
            self.add_error("date_from", f"Choose a range of at most {MAX_RANGE_DAYS} days.")
        cleaned["date_from"], cleaned["date_to"] = start, end
        return cleaned

    def range(self):
        """(start, end) as dates; falls back to this month when the form is invalid."""
        if self.is_valid():
            return self.cleaned_data["date_from"], self.cleaned_data["date_to"]
        today = timezone.localdate()
        return today.replace(day=1), today


def day_bounds(start: dt.date, end: dt.date):
    """Aware datetimes [start 00:00, end+1 00:00) in the local time zone."""
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(dt.datetime.combine(start, dt.time.min), tz)
    hi = timezone.make_aware(dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min), tz)
    return lo, hi
