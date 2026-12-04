"""Views: the public website enquiry endpoint, the WhatsApp webhook, and the owner-only
Integrations screen that shows queue health (durable outbox/inbox) and lets the owner turn an
integration on and configure it."""

from __future__ import annotations

import json
import logging

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.permissions import owner_required
from apps.accounts.throttle import client_ip
from apps.customers.phone import normalize_phone
from apps.customers.selectors import phone_matches
from apps.leads.models import Activity
from apps.organizations.models import Branch

from . import services
from .forms import RazorpayAttachLinkForm, RazorpayPaymentLinkForm, WebsiteEnquiryForm
from .models import InboundEvent, IntegrationSettings, OutboundTask
from .providers import facebook_leads, razorpay, whatsapp

logger = logging.getLogger(__name__)

# A public form embedded on someone else's website posts cross-origin, so Django's cookie-based
# CSRF token cannot apply here; the honeypot field and the IP rate limit stand in for it instead.
GENERIC_THANKS = "Thanks — we've received your enquiry and will contact you soon."
GENERIC_PROBLEM = "We couldn't record your enquiry right now. Please call or WhatsApp us instead."


@csrf_exempt
@require_http_methods(["GET", "POST"])
def website_enquiry(request):
    """Public, unauthenticated. GET shows a plain embeddable form (for trying it out without a
    real website yet); POST is what the business's own site's form would submit to."""
    if request.method == "GET":
        return render(request, "integrations/website_enquiry_form.html", {"form": WebsiteEnquiryForm()})

    ip = client_ip(request)
    if services.is_rate_limited(ip):
        return render(request, "integrations/website_enquiry_result.html", {"ok": False, "message": GENERIC_PROBLEM})
    services.record_attempt(ip)

    form = WebsiteEnquiryForm(request.POST)
    if not form.is_valid():
        # A filled-in honeypot fails the same way as any other bad input: no hint to a bot that
        # it was specifically caught, and no partial lead is ever created from a bad submission.
        return render(request, "integrations/website_enquiry_form.html", {"form": form})

    try:
        services.intake_website_enquiry(form.cleaned_data, ip)
    except services.WebsiteIntakeError:
        return render(request, "integrations/website_enquiry_result.html", {"ok": False, "message": GENERIC_PROBLEM})
    return render(request, "integrations/website_enquiry_result.html", {"ok": True, "message": GENERIC_THANKS})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def whatsapp_webhook(request):
    """Meta's WhatsApp Cloud API webhook: GET is the one-time subscription challenge, POST is
    every message/status event afterward. Public, unauthenticated (Meta cannot log in) —
    ``verify_signature``/``WHATSAPP_VERIFY_TOKEN`` are what stand in for auth here."""
    if request.method == "GET":
        if (
            request.GET.get("hub.mode") == "subscribe"
            and settings.WHATSAPP_VERIFY_TOKEN
            and request.GET.get("hub.verify_token") == settings.WHATSAPP_VERIFY_TOKEN
        ):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponseForbidden("Verification failed.")

    if not whatsapp.verify_signature(request.body, request.META.get("HTTP_X_HUB_SIGNATURE_256")):
        return HttpResponseForbidden("Invalid signature.")

    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)

    for parsed in whatsapp.parse_webhook_payload(payload):
        event, is_new = services.record_inbound("whatsapp", parsed["event_id"], parsed)
        if not is_new:
            continue  # Meta retried a delivery we already processed.
        try:
            _apply_whatsapp_event(parsed)
        except Exception:  # noqa: BLE001 - one bad event must not break the rest of the batch
            logger.exception("Failed to process WhatsApp event %s", parsed["event_id"])
            event.status = InboundEvent.Status.FAILED
            event.error = "See server logs."
        else:
            event.status = InboundEvent.Status.PROCESSED
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
    # Meta requires a fast 200 regardless of what happened above, or it will retry the whole batch.
    return HttpResponse("OK")


def _apply_whatsapp_event(parsed: dict) -> None:
    if parsed["kind"] != "message" or not parsed.get("from"):
        return  # Status updates (sent/delivered/read) are recorded above; nothing further to do yet.
    try:
        from_number = normalize_phone(parsed["from"])
    except ValidationError:
        return  # Meta sent something that doesn't parse as a phone number; nothing to match.
    customer = phone_matches([from_number]).first()
    if customer is None:
        return  # No matching customer: visible in the inbox list, not attached to anything.
    lead = customer.leads.filter(status="open").order_by("-updated_at").first()
    if lead is None:
        return
    Activity.objects.create(
        lead=lead,
        kind=Activity.Kind.CONTACT,
        actor=None,
        body=parsed.get("text", ""),
        data={"channel": "WhatsApp (incoming)"},
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def facebook_leads_webhook(request):
    """Meta's Lead Ads webhook (``leadgen`` field): same GET verify-challenge / POST signed-event
    shape as the WhatsApp webhook, a different app secret/verify token (usually a different Meta
    App — see docs/architecture.md)."""
    if request.method == "GET":
        if (
            request.GET.get("hub.mode") == "subscribe"
            and settings.META_VERIFY_TOKEN
            and request.GET.get("hub.verify_token") == settings.META_VERIFY_TOKEN
        ):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponseForbidden("Verification failed.")

    if not facebook_leads.verify_signature(request.body, request.META.get("HTTP_X_HUB_SIGNATURE_256")):
        return HttpResponseForbidden("Invalid signature.")

    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)

    for parsed in facebook_leads.parse_webhook_payload(payload):
        event, is_new = services.record_inbound("facebook_leads", parsed["event_id"], parsed)
        if not is_new:
            continue
        try:
            services.intake_facebook_lead(parsed["leadgen_id"])
        except Exception:  # noqa: BLE001 - one bad lead must not break the rest of the batch
            logger.exception("Failed to process Facebook/Instagram lead %s", parsed["leadgen_id"])
            event.status = InboundEvent.Status.FAILED
            event.error = "See server logs."
        else:
            event.status = InboundEvent.Status.PROCESSED
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
    return HttpResponse("OK")


@csrf_exempt
@require_http_methods(["POST"])
def razorpay_webhook(request):
    """Razorpay's webhook: POST only, ``X-Razorpay-Signature`` (HMAC-SHA256 of the raw body).
    Only a verified, previously-unseen ``payment_link.paid`` event ever touches the ledger;
    unsupported and malformed payloads are ignored."""
    if not razorpay.verify_webhook_signature(request.body, request.META.get("HTTP_X_RAZORPAY_SIGNATURE")):
        return HttpResponseForbidden("Invalid signature.")

    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)

    parsed = razorpay.parse_webhook_event(payload)
    if parsed is None:
        return HttpResponse("OK")  # an event type this integration doesn't act on

    event, _is_new = services.record_inbound("razorpay", parsed["event_id"], parsed)
    try:
        services.process_razorpay_event(event.pk)
    except Exception:  # noqa: BLE001 - retain the signed event for owner review and provider retries
        logger.exception("Failed to apply Razorpay payment event %s", parsed["event_id"])
        event.status = InboundEvent.Status.FAILED
        event.error = "Payment needs reconciliation."
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
    return HttpResponse("OK")


class IntegrationSettingsForm(forms.ModelForm):
    class Meta:
        model = IntegrationSettings
        fields = [
            "website_enabled",
            "facebook_leads_enabled",
            "google_calendar_enabled",
            "website_intake_branch",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["website_intake_branch"].queryset = Branch.objects.filter(is_active=True)
        self.fields["website_intake_branch"].required = False
        self.fields["website_intake_branch"].label = "Automated intake branch (website form + Facebook/Instagram leads)"


@owner_required
@require_GET
def dashboard(request):
    settings_row = IntegrationSettings.current()
    counted = dict(OutboundTask.objects.values_list("status").annotate(n=Count("id")))
    outbox_rows = [(label, counted.get(key, 0)) for key, label in OutboundTask.Status.choices]
    inbox_counted = dict(InboundEvent.objects.values_list("status").annotate(n=Count("id")))
    inbox_rows = [(label, inbox_counted.get(key, 0)) for key, label in InboundEvent.Status.choices]
    recent_errors = OutboundTask.objects.filter(
        status__in=[OutboundTask.Status.FAILED, OutboundTask.Status.NEEDS_ATTENTION]
    ).order_by("-updated_at")[:20]
    recent_inbound_errors = InboundEvent.objects.filter(
        provider="razorpay", status=InboundEvent.Status.FAILED
    ).order_by("-received_at")[:20]
    return render(
        request,
        "integrations/dashboard.html",
        {
            "settings_form": IntegrationSettingsForm(instance=settings_row),
            "outbox_rows": outbox_rows,
            "inbox_rows": inbox_rows,
            "recent_errors": recent_errors,
            "recent_inbound_errors": recent_inbound_errors,
            "public_form_url": request.build_absolute_uri("/public/enquiry/"),
            "razorpay_configured": razorpay.is_configured(),
        },
    )


@owner_required
@require_http_methods(["POST"])
def settings_update(request):
    settings_row = IntegrationSettings.current()
    form = IntegrationSettingsForm(request.POST, instance=settings_row)
    if form.is_valid():
        form.save()
        messages.success(request, "Integration settings saved.")
    else:
        messages.error(request, "Could not save: " + form.errors.as_text())
    return redirect("integrations:dashboard")


@owner_required
@require_http_methods(["POST"])
def outbox_retry(request, pk):
    task = get_object_or_404(
        OutboundTask,
        pk=pk,
        status__in=[OutboundTask.Status.FAILED, OutboundTask.Status.NEEDS_ATTENTION],
    )
    if task.result.get("reservation_released"):
        raise Http404
    if task.provider == "tally" and task.result.get("xml_sha256"):
        messages.error(request, "Resolve the prepared Tally voucher by uploading its saved XML.")
        return redirect("integrations:accounting")
    if (
        task.provider == "razorpay"
        and task.kind == "create_payment_link"
        and request.POST.get("confirm_provider_checked") != "yes"
    ):
        messages.error(request, "Confirm that no active payment link exists before retrying.")
        return redirect("integrations:dashboard")
    task.status = OutboundTask.Status.QUEUED
    task.attempts = 0
    task.last_error = ""
    task.next_attempt_at = timezone.now()
    task.save(update_fields=["status", "attempts", "last_error", "next_attempt_at", "updated_at"])
    messages.success(request, f"Queued {task.get_provider_display()} task for retry.")
    return redirect("integrations:dashboard")


@owner_required
@require_http_methods(["POST"])
def payment_link_release(request, pk):
    task = get_object_or_404(
        OutboundTask,
        pk=pk,
        provider="razorpay",
        kind="create_payment_link",
        status__in=[OutboundTask.Status.SENT, OutboundTask.Status.NEEDS_ATTENTION],
    )
    if task.content_type is None or task.content_type.model != "deal":
        raise Http404
    deal = task.related_object
    if deal is None:
        raise Http404
    lead_id = deal.lead_id
    if request.POST.get("confirm_provider_checked") != "yes":
        messages.error(request, "Verify the link in Razorpay and confirm before releasing its reservation.")
        return redirect("leads:detail", pk=lead_id)
    try:
        released = services.release_razorpay_link_reservation(task.pk, request)
    except services.RazorpayReconciliationError as exc:
        messages.error(request, str(exc))
    else:
        if released:
            messages.success(request, "Payment-link reservation released after your provider-side confirmation.")
        else:
            messages.info(request, "Payment-link reservation was already released.")
    return redirect("leads:detail", pk=lead_id)


@owner_required
@require_http_methods(["POST"])
def payment_link_attach(request, pk):
    task = get_object_or_404(
        OutboundTask,
        pk=pk,
        provider="razorpay",
        kind="create_payment_link",
        status__in=[OutboundTask.Status.SENT, OutboundTask.Status.NEEDS_ATTENTION],
    )
    if task.content_type is None or task.content_type.model != "deal":
        raise Http404
    deal = task.related_object
    if deal is None:
        raise Http404
    lead_id = deal.lead_id
    form = RazorpayAttachLinkForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Could not adopt the link: " + form.errors.as_text())
        return redirect("integrations:dashboard")
    try:
        services.attach_razorpay_payment_link(
            task.pk,
            payment_link_id=form.cleaned_data["payment_link_id"],
            short_url=form.cleaned_data["short_url"],
            request=request,
        )
    except services.RazorpayReconciliationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Razorpay payment link adopted for this sale.")
    return redirect("leads:detail", pk=lead_id)


@owner_required
@require_http_methods(["POST"])
def inbound_retry(request, pk):
    event = get_object_or_404(
        InboundEvent,
        pk=pk,
        provider="razorpay",
        status=InboundEvent.Status.FAILED,
    )
    try:
        services.process_razorpay_event(event.pk)
    except Exception as exc:  # noqa: BLE001 - failed payments remain visible for reconciliation
        logger.exception("Owner retry failed for Razorpay event %s", event.external_event_id)
        event.refresh_from_db()
        event.status = InboundEvent.Status.FAILED
        event.error = str(exc)[:1000]
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "error", "processed_at"])
        messages.error(request, f"Razorpay event still needs reconciliation: {exc}")
    else:
        messages.success(request, "Razorpay payment event processed.")
    return redirect("integrations:dashboard")


@login_required
@require_http_methods(["POST"])
def payment_link(request, lead_id):
    from apps.leads.selectors import leads_for
    from apps.sales.selectors import balance_of

    lead = get_object_or_404(leads_for(request.user).select_related("deal__customer"), pk=lead_id)
    deal = getattr(lead, "deal", None)
    if deal is None or not deal.is_active:
        messages.error(request, "A payment link is available only for an active sale or booking.")
        return redirect("leads:detail", pk=lead.pk)
    if not razorpay.is_configured():
        messages.error(request, "Razorpay is disabled or not fully configured.")
        return redirect("leads:detail", pk=lead.pk)

    _received, pending = balance_of(deal)
    if pending <= 0:
        messages.error(request, "There is no outstanding balance for this sale or booking.")
        return redirect("leads:detail", pk=lead.pk)
    form = RazorpayPaymentLinkForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a valid payment amount.")
    else:
        try:
            services.enqueue_razorpay_payment_link(deal, amount=form.cleaned_data["amount"])
        except services.RazorpayReconciliationError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"Payment link queued for ₹{form.cleaned_data['amount']}. "
                "It will be created when Razorpay is configured and the office is online.",
            )
    return redirect("leads:detail", pk=lead.pk)


@login_required
@require_GET
def quotation_pdf(request, lead_id):
    """Download a quotation PDF for a lead. Fully offline — no integration needs to be
    configured; see apps.integrations.pdf."""
    from apps.leads.selectors import leads_for

    from .pdf import render_quotation_pdf

    lead = get_object_or_404(leads_for(request.user).select_related("customer", "assigned_to"), pk=lead_id)
    from apps.travel.models import Quotation

    quotation_id = request.GET.get("quotation")
    quotation = None
    if "quotation" in request.GET:
        if not quotation_id or not str(quotation_id).isdigit():
            raise Http404
        quotation = Quotation.objects.filter(
            pk=quotation_id,
            lead=lead,
        ).first()
        if quotation is None:
            raise Http404
    pdf_bytes = render_quotation_pdf(lead, quotation)
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    version = f"-v{quotation.version}" if quotation is not None else ""
    response["Content-Disposition"] = f'attachment; filename="quotation-{lead.pk}{version}.pdf"'
    return response


@login_required
@require_http_methods(["POST"])
def email_quotation(request, lead_id):
    from apps.leads.selectors import leads_for

    lead = get_object_or_404(leads_for(request.user).select_related("customer", "assigned_to"), pk=lead_id)
    if not lead.customer.email:
        messages.error(request, "This customer has no email address on file.")
    else:
        quotation_id = request.POST.get("quotation_id", "")
        if not quotation_id.isdigit():
            messages.error(request, "Select a quotation version before emailing it.")
        else:
            try:
                services.enqueue_quotation_email(lead, int(quotation_id))
            except services.QuotationDeliveryError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"Quotation queued to email to {lead.customer.email}.")
    return redirect("leads:detail", pk=lead.pk)
