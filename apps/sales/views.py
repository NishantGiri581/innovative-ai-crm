import uuid
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.assignment import can_reassign
from apps.leads.selectors import leads_for
from apps.leads.services import LeadActionError

from . import services
from .forms import AmountCorrectionForm, CloseLostForm, CloseWonForm, PaymentForm, ReasonForm
from .selectors import deals_for


def _errors(form):
    return " ".join(e for errs in form.errors.values() for e in errs)


def _lead(request, pk):
    return get_object_or_404(
        leads_for(request.user).select_related("customer", "pipeline", "stage", "branch", "assigned_to"), pk=pk
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def close_won(request, pk):
    lead = _lead(request, pk)
    if lead.pipeline.is_travel:
        return redirect("travel:confirm_booking", pk=pk)
    if not lead.is_open:
        messages.info(request, "This enquiry is already closed.")
        return redirect("leads:detail", pk=pk)
    form = CloseWonForm(request.POST or None, lead=lead)
    if request.method == "POST" and form.is_valid():
        cd = form.cleaned_data
        try:
            services.close_won(
                request,
                leads_for(request.user),
                pk,
                amount=cd["amount"],
                won_on=cd["won_on"],
                notes=cd["notes"],
                expected_version=cd.get("lead_version") or None,
            )
        except services.AlreadyClosed:
            messages.info(request, "This enquiry was already closed.")
        except LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Sale recorded. Well done!")
        return redirect("leads:detail", pk=pk)
    return render(request, "sales/close_won.html", {"lead": lead, "form": form})


@login_required
@require_POST
def close_lost(request, pk):
    _lead(request, pk)
    form = CloseLostForm(request.POST)
    if not form.is_valid():
        messages.error(request, _errors(form))
        return redirect("leads:detail", pk=pk)
    cd = form.cleaned_data
    try:
        services.close_lost(
            request,
            leads_for(request.user),
            pk,
            reason=cd["reason"],
            notes=cd["notes"],
            expected_version=cd.get("lead_version") or None,
        )
    except services.AlreadyClosed:
        messages.info(request, "This enquiry was already closed.")
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Enquiry closed as lost.")
    return redirect("leads:detail", pk=pk)


@login_required
@require_POST
def reopen(request, pk):
    if not can_reassign(request.user):
        raise Http404
    _lead(request, pk)
    try:
        services.reopen_lost(
            request, leads_for(request.user), pk, expected_version=request.POST.get("lead_version") or None
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Enquiry reopened.")
    return redirect("leads:detail", pk=pk)


@login_required
@require_POST
def add_payment(request, deal_pk):
    deal = get_object_or_404(deals_for(request.user).select_related("lead"), pk=deal_pk)
    form = PaymentForm(request.POST, deal=deal)
    if not form.is_valid():
        messages.error(request, _errors(form))
        return redirect("leads:detail", pk=deal.lead_id)
    cd = form.cleaned_data
    try:
        _, created = services.record_payment(
            request,
            deals_for(request.user),
            deal.pk,
            amount=cd["amount"],
            received_on=cd["received_on"],
            method=cd["method"],
            reference=cd["reference"],
            note=cd["note"],
            token=cd.get("creation_token"),
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        if created:
            messages.success(request, "Payment recorded.")
    return redirect("leads:detail", pk=deal.lead_id)


@login_required
@require_POST
def void_payment(request, payment_pk):
    if not can_reassign(request.user):
        raise Http404
    form = ReasonForm(request.POST)
    scoped = deals_for(request.user)
    from .models import Payment

    payment = get_object_or_404(Payment.objects.filter(deal__in=scoped.values("pk")), pk=payment_pk)
    if not form.is_valid():
        messages.error(request, "Give a reason for voiding this payment entry.")
        return redirect("leads:detail", pk=payment.deal.lead_id)
    try:
        services.void_payment(request, scoped, payment.pk, reason=form.cleaned_data["reason"])
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Payment entry voided. It stays in the history.")
    return redirect("leads:detail", pk=payment.deal.lead_id)


@login_required
@require_POST
def cancel_sale(request, deal_pk):
    if not can_reassign(request.user):
        raise Http404
    deal = get_object_or_404(deals_for(request.user), pk=deal_pk)
    form = ReasonForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Give a reason for cancelling the sale.")
        return redirect("leads:detail", pk=deal.lead_id)
    try:
        services.cancel_sale(request, deals_for(request.user), deal.pk, reason=form.cleaned_data["reason"])
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Sale cancelled. Its history and payment entries are kept.")
    return redirect("leads:detail", pk=deal.lead_id)


@login_required
@require_POST
def correct_amount(request, deal_pk):
    if not can_reassign(request.user):
        raise Http404
    deal = get_object_or_404(deals_for(request.user), pk=deal_pk)
    form = AmountCorrectionForm(request.POST)
    if not form.is_valid():
        messages.error(request, _errors(form))
        return redirect("leads:detail", pk=deal.lead_id)
    try:
        services.correct_amount(
            request,
            deals_for(request.user),
            deal.pk,
            amount=form.cleaned_data["amount"],
            reason=form.cleaned_data["reason"],
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Amount corrected.")
    return redirect("leads:detail", pk=deal.lead_id)


def deal_context(request, lead):
    """Context for the deal / payments card on the enquiry page."""
    from apps.integrations.services import razorpay_reserved_amount
    from apps.travel.models import TravelRefund

    from .selectors import balance_of

    deal = getattr(lead, "deal", None)
    if deal is None:
        return {}
    received, pending = balance_of(deal)
    refunded = Decimal("0.00")
    if not deal.is_active and lead.pipeline.is_travel:
        refunded = (
            TravelRefund.objects.filter(cancellation__lead=lead, status=TravelRefund.Status.PAID)
            .values_list("amount", flat=True)
            .first()
            or refunded
        )
    reserved = razorpay_reserved_amount(deal)
    available = max(pending - reserved, Decimal("0.00"))
    return {
        "deal": deal,
        "received": received,
        "pending": pending,
        "refunded": refunded,
        "net_received": received - refunded,
        "reserved_payment_links": reserved,
        "available_after_link_reservations": available,
        "payments": deal.payments.select_related("recorded_by", "voided_by").order_by("received_on", "id"),
        "payment_form": PaymentForm(deal=deal, initial={"creation_token": uuid.uuid4(), "amount": available})
        if deal.is_active and available > 0
        else None,
        "can_void": can_reassign(request.user),
        "amount_form": AmountCorrectionForm(initial={"amount": deal.amount}) if deal.is_active else None,
    }
