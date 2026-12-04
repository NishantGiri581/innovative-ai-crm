from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.assignment import can_reassign
from apps.accounts.permissions import is_owner
from apps.leads.selectors import leads_for
from apps.leads.services import LeadActionError
from apps.organizations.gst import UTGST_CODES

from . import finance
from .billing import PAISE
from .forms import DateInput
from .models import CreditNote, FinanceEntry, TravelRefund, TravelSupplier

Kind = FinanceEntry.Kind


class PositiveMoney(forms.DecimalField):
    def __init__(self, **kwargs):
        super().__init__(max_digits=12, decimal_places=2, min_value=PAISE, **kwargs)


class CreditForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    taxable_amount = PositiveMoney(label="Taxable amount to credit (before GST)")
    reason = forms.CharField(max_length=200)


class CostForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    posted_on = forms.DateField(label="Entry date", widget=DateInput())
    due_on = forms.DateField(label="Bill due date", widget=DateInput())
    amount = PositiveMoney()
    reference = forms.CharField(max_length=80)
    description = forms.CharField(max_length=200, required=False)
    vendor = forms.ModelChoiceField(queryset=TravelSupplier.objects.all())
    bill = forms.ModelChoiceField(queryset=FinanceEntry.objects.none())
    advance = forms.ModelChoiceField(queryset=FinanceEntry.objects.none())

    def __init__(self, *args, lead, kind, **kwargs):
        super().__init__(*args, **kwargs)
        extra = {
            Kind.BILL: {"vendor", "due_on", "reference"},
            Kind.ADVANCE: {"vendor", "reference"},
            Kind.SETTLEMENT: {"bill", "reference"},
            Kind.APPLICATION: {"bill", "advance"},
            Kind.EXPENSE: set(),
        }[kind]
        for name in set(self.fields) - {"token", "posted_on", "amount", "description"} - extra:
            del self.fields[name]
        for field, target_kind in (("bill", Kind.BILL), ("advance", Kind.ADVANCE)):
            if field in self.fields:
                self.fields[field].queryset = lead.finance_entries.filter(kind=target_kind).select_related("vendor")
                self.fields[field].label_from_instance = lambda row: (
                    f"{row.vendor} · {row.reference} · INR {row.amount}"
                )
        if kind == Kind.EXPENSE:
            self.fields["description"].required = True


class ReconciliationForm(forms.Form):
    posted_on = forms.DateField(label="Statement date", widget=DateInput())
    amount = PositiveMoney(label="Amount paid")
    payout_reference = forms.CharField(max_length=80)
    reference = forms.CharField(label="Statement reference", max_length=80)


class VoidForm(forms.Form):
    entry_id = forms.IntegerField(min_value=1, max_value=9223372036854775807)
    reason = forms.CharField(max_length=200)


def _lead(user, pk):
    if not can_reassign(user):
        raise Http404
    return get_object_or_404(
        leads_for(user)
        .filter(pipeline__preset="travel")
        .select_related("customer", "travel_invoice", "travel_cancellation"),
        pk=pk,
    )


def _handle(request, lead):
    action = request.POST.get("action")
    if action in finance.COST_KINDS:
        form = CostForm(request.POST, lead=lead, kind=action)
        operation = finance.post_cost
    elif action == "credit":
        form, operation = CreditForm(request.POST), finance.post_credit_note
    elif action == "reconcile":
        form, operation = ReconciliationForm(request.POST), finance.reconcile_refund
    elif action == "void":
        form, operation = VoidForm(request.POST), finance.void_entry
    else:
        return HttpResponseBadRequest("Unknown finance action.")

    if not form.is_valid():
        messages.error(request, " ".join(error for errors in form.errors.values() for error in errors))
    else:
        data = form.cleaned_data
        if action in finance.COST_KINDS:
            data["kind"] = action
            for name in ("vendor", "bill", "advance"):
                if name in data:
                    data[f"{name}_id"] = data.pop(name).pk
        try:
            operation(request, lead.pk, **data)
        except LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Trip finance updated.")
    return redirect("travel:finance", pk=lead.pk)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("reference", "payout_reference")
def detail(request, pk):
    lead = _lead(request.user, pk)
    can_post = is_owner(request.user)
    if request.method == "POST":
        if not can_post:
            raise Http404
        return _handle(request, lead)
    context = finance.position(lead)
    cancellation = getattr(lead, "travel_cancellation", None)
    refund = TravelRefund.objects.filter(cancellation=cancellation).first() if cancellation else None
    history = lead.finance_entries.select_related("note", "vendor", "posted_by", "void_entry")
    context.update(
        lead=lead,
        can_post=can_post,
        cancellation=cancellation,
        refund=refund,
        reconciliation=refund.journal.filter(kind=Kind.REFUND_RECONCILED).first() if refund else None,
        history=Paginator(history, 40).get_page(request.GET.get("page")),
        voidable=[*finance.COST_KINDS, Kind.CREDIT],
    )
    if can_post:
        context.update(
            credit_form=CreditForm(initial={"token": uuid4()}) if cancellation and context["invoice"] else None,
            reconciliation_form=ReconciliationForm(initial={"posted_on": timezone.localdate()}),
            cost_forms=[
                (
                    kind,
                    kind.label,
                    CostForm(lead=lead, kind=kind, initial={"token": uuid4(), "posted_on": timezone.localdate()}),
                )
                for kind in finance.COST_KINDS
            ],
        )
    return render(request, "travel/finance.html", context)


@never_cache
@login_required
@require_GET
def credit_note(request, pk, note_id):
    lead = _lead(request.user, pk)
    note = get_object_or_404(
        CreditNote.objects.select_related("invoice", "entry__void_entry", "entry__posted_by"),
        pk=note_id,
        invoice__lead=lead,
    )
    return render(
        request,
        "travel/credit_note.html",
        {
            "lead": lead,
            "note": note,
            "invoice": note.invoice,
            "local_tax": "UTGST" if note.invoice.place_of_supply in UTGST_CODES else "SGST",
        },
    )
