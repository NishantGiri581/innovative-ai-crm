from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.assignment import can_reassign
from apps.accounts.permissions import is_owner
from apps.leads.selectors import leads_for
from apps.leads.services import LeadActionError
from apps.sales.selectors import balance_of

from . import booking_services, refunds
from .models import FinanceEntry, TravelCancellation, TravelRefund


class AssessmentForm(forms.Form):
    supplier_penalty = forms.DecimalField(
        required=False,
        max_digits=12,
        decimal_places=2,
        min_value=0,
        help_text="Enter the supplier's recorded penalty. Leave blank while it is unknown.",
    )
    eligible_amount = forms.DecimalField(
        label="Eligible refund",
        required=False,
        max_digits=12,
        decimal_places=2,
        min_value=0,
        help_text="Enter the agreed customer refund, zero for ineligible, or leave blank for later assessment.",
    )


class CancellationForm(AssessmentForm):
    reason = forms.CharField(max_length=200, widget=forms.Textarea(attrs={"rows": 3}))
    field_order = ("reason", "supplier_penalty", "eligible_amount")


class ReviewForm(forms.Form):
    note = forms.CharField(max_length=200, required=False)


class PayoutForm(forms.Form):
    paid_on = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    reference = forms.CharField(max_length=80, label="External payout reference")


def _scoped_lead(request, pk):
    if not can_reassign(request.user):
        raise Http404
    return get_object_or_404(leads_for(request.user).filter(pipeline__preset="travel").select_related("deal"), pk=pk)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def cancel_booking(request, pk):
    lead = _scoped_lead(request, pk)
    if request.method == "GET" and TravelCancellation.objects.filter(lead=lead).exists():
        return redirect("travel:cancellation_detail", pk=pk)
    form = CancellationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if not form.is_valid():
            messages.error(request, " ".join(error for errors in form.errors.values() for error in errors))
        else:
            try:
                booking_services.cancel_booking(request, leads_for(request.user), pk, **form.cleaned_data)
            except LeadActionError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Travel cancellation is recorded.")
                return redirect("travel:cancellation_detail", pk=pk)
        return redirect("leads:detail", pk=pk)
    deal = getattr(lead, "deal", None)
    return render(
        request,
        "travel/cancel_trip.html",
        {
            "lead": lead,
            "form": form,
            "received": balance_of(deal)[0] if deal else 0,
        },
    )


@never_cache
@login_required
@require_GET
def detail(request, pk):
    lead = _scoped_lead(request, pk)
    case = get_object_or_404(
        TravelCancellation.objects.select_related(
            "cancelled_by", "refund", "refund__reviewed_by", "refund__recorded_by"
        ),
        lead=lead,
    )
    assessment = AssessmentForm()
    if case.supplier_penalty is not None:
        del assessment.fields["supplier_penalty"]
    if case.eligible_amount is not None:
        del assessment.fields["eligible_amount"]
    refund = getattr(case, "refund", None)
    return render(
        request,
        "travel/cancellation.html",
        {
            "lead": lead,
            "case": case,
            "refund": refund,
            "refund_reconciled": (
                refund.journal.filter(kind=FinanceEntry.Kind.REFUND_RECONCILED).exists()
                if refund and refund.status == TravelRefund.Status.PAID
                else False
            ),
            "assessment": assessment,
            "can_review": is_owner(request.user),
            "payout_form": PayoutForm(),
        },
    )


@never_cache
@login_required
@require_POST
@sensitive_post_parameters("reference", "note")
def refund_action(request, pk):
    lead = _scoped_lead(request, pk)
    get_object_or_404(TravelCancellation, lead=lead)
    action = request.POST.get("action")
    if action == "assess":
        form_class, operation = AssessmentForm, refunds.assess
    elif action in {"approve", "reject"}:
        if not is_owner(request.user):
            raise Http404
        form_class, operation = ReviewForm, refunds.review
    elif action == "record_paid":
        form_class, operation = PayoutForm, refunds.record_paid
    else:
        return HttpResponseBadRequest("Unknown refund action.")
    form = form_class(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        if operation is refunds.review:
            data["approve"] = action == "approve"
        try:
            operation(request, leads_for(request.user), lead.pk, **data)
        except LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Cancellation and refund details saved.")
    else:
        messages.error(request, " ".join(error for errors in form.errors.values() for error in errors))
    return redirect("travel:cancellation_detail", pk=pk)
