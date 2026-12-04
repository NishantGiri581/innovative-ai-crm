from datetime import date
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.assignment import can_reassign
from apps.leads.selectors import leads_for
from apps.leads.services import LeadActionError
from apps.organizations.gst import GSTIN_FORMAT, STATE_NAMES, UTGST_CODES
from apps.organizations.models import Business
from apps.sales.models import Payment

from . import billing
from .models import Quotation, TravelInvoice


class InvoiceForm(forms.Form):
    quotation = forms.ModelChoiceField(queryset=Quotation.objects.none(), required=False, empty_label="Booking price")
    due_on = forms.DateField(
        label="Invoice due date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    billing_address = forms.CharField(max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 3}))
    customer_gstin = forms.CharField(label="Recipient GSTIN", max_length=15, required=False)
    place_of_supply = forms.ChoiceField(
        choices=[
            ("", "Select the place of supply"),
            *((code, f"{name} ({code})") for code, name in STATE_NAMES.items()),
        ],
        required=False,
        help_text="Select the applicable state or union territory. The CRM does not infer it.",
    )
    installments = forms.CharField(
        max_length=1600,
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="For multiple installments, enter one date and INR amount per line: YYYY-MM-DD | 5000.00. "
        "Leave blank for one payment on the invoice due date.",
    )

    def __init__(self, *args, lead, **kwargs):
        super().__init__(*args, **kwargs)
        accepted = lead.quotations.filter(status=Quotation.Status.ACCEPTED)
        self.fields["quotation"].queryset = accepted
        self.initial.setdefault("quotation", accepted.first())
        self.initial.setdefault("billing_address", lead.customer.address)
        if lead.branch.business.gst_mode == Business.GSTMode.GST:
            self.fields["place_of_supply"].required = True
            self.fields["billing_address"].required = True

    def clean_customer_gstin(self):
        value = self.cleaned_data["customer_gstin"].upper()
        if value:
            GSTIN_FORMAT(value)
            if value[:2] not in STATE_NAMES:
                raise forms.ValidationError("The recipient GSTIN must use a supported state code.")
        return value

    def clean_installments(self):
        rows = []
        money = forms.DecimalField(max_digits=12, decimal_places=2, min_value=billing.PAISE)
        for line in self.cleaned_data["installments"].splitlines():
            if not line.strip():
                continue
            day, _, raw_amount = line.partition("|")
            try:
                due = date.fromisoformat(day.strip())
                if day.strip() != due.isoformat():
                    raise ValueError
                amount = money.clean(raw_amount.strip())
            except (ValueError, forms.ValidationError) as exc:
                raise forms.ValidationError("Use one YYYY-MM-DD | amount with exact paise per line.") from exc
            rows.append((due, amount))
        return rows


def _lead(user, pk):
    return get_object_or_404(
        leads_for(user)
        .filter(pipeline__preset="travel")
        .select_related(
            "customer",
            "branch__business",
            "deal",
            "deal__booking",
            "travel_invoice",
        ),
        pk=pk,
    )


def _issued_context(lead, invoice):
    deal = getattr(lead, "deal", None)
    booking = getattr(deal, "booking", None)
    cancelled = (
        lead.status == lead.Status.LOST or (deal and not deal.is_active) or (booking and booking.status == "cancelled")
    )
    installments = list(billing.installments_with_paid(invoice))
    total_applied = sum((item.applied for item in installments), billing.ZERO)
    today = timezone.localdate()
    for item in installments:
        item.balance = item.amount - item.applied
    if cancelled:
        status = "Cancelled"
    elif total_applied == invoice.total:
        status = "Paid"
    elif any(item.balance > 0 and item.due_on < today for item in installments):
        status = "Overdue"
    elif total_applied:
        status = "Partially paid"
    else:
        status = "Issued"
    return {
        "lead": lead,
        "invoice": invoice,
        "installments": installments,
        "total_applied": total_applied,
        "outstanding": billing.ZERO if cancelled else invoice.total - total_applied,
        "status": status,
        "cancelled": cancelled,
        "deal": deal,
        "booking": booking,
        "local_tax": "UTGST" if invoice.place_of_supply in UTGST_CODES else "SGST",
        "local_gst_rate": invoice.gst_rate / Decimal("2"),
    }


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("billing_address", "customer_gstin")
def invoice(request, pk):
    lead = _lead(request.user, pk)
    issued = getattr(lead, "travel_invoice", None)
    can_manage = can_reassign(request.user)
    if (request.method == "POST" or issued is None) and not can_manage:
        raise Http404
    if issued:
        if request.method == "POST":
            messages.info(request, "The invoice is already issued. Its billing details and schedule are fixed.")
            return redirect("travel:invoice", pk=pk)
        context = _issued_context(lead, issued)
        if can_manage:
            context["history"] = issued.reconciliations.select_related("payment", "applied_by").order_by("-id")
            if context["booking"] and not context["cancelled"]:
                context["unallocated"] = Payment.objects.filter(
                    deal=context["deal"],
                    is_void=False,
                    invoice_reconciliation__isnull=True,
                )
        return render(request, "travel/invoice.html", context)
    form = InvoiceForm(request.POST if request.method == "POST" else None, lead=lead)
    if request.method == "POST" and form.is_valid():
        try:
            billing.issue_invoice(request, leads_for(request.user), pk, **form.cleaned_data)
        except LeadActionError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Invoice issued.")
            return redirect("travel:invoice", pk=pk)
    return render(request, "travel/invoice_issue.html", {"lead": lead, "form": form})


@never_cache
@login_required
@require_POST
def reconcile(request, pk):
    lead = _lead(request.user, pk)
    if not can_reassign(request.user) or not hasattr(lead, "travel_invoice"):
        raise Http404
    try:
        payment_id = forms.IntegerField(min_value=1, max_value=9223372036854775807).clean(request.POST.get("payment"))
        billing.apply_payment(request, leads_for(request.user), pk, payment_id)
    except (LeadActionError, forms.ValidationError) as exc:
        messages.error(request, str(exc) if isinstance(exc, LeadActionError) else exc.messages[0])
    else:
        messages.success(request, "Payment reconciled.")
    return redirect("travel:invoice", pk=pk)


@never_cache
@login_required
@require_GET
def print_invoice(request, pk):
    lead = _lead(request.user, pk)
    issued = get_object_or_404(TravelInvoice, lead=lead)
    return render(request, "travel/invoice_print.html", _issued_context(lead, issued))
