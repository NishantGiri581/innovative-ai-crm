"""Views: the public website enquiry endpoint, the WhatsApp webhook, and the owner-only
Integrations screen that shows queue health (durable outbox/inbox) and lets the owner turn an
integration on and configure it."""

from __future__ import annotations

import hmac
import json
import logging
import uuid

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.permissions import owner_required
from apps.accounts.throttle import client_ip
from apps.organizations.models import Branch

from . import inbound, services
from .communications import REPLY_KIND
from .forms import RazorpayAttachLinkForm, RazorpayPaymentLinkForm, WebsiteEnquiryForm
from .models import InboundEvent, IntegrationSettings, OutboundTask, Provider, QueueReconciliation
from .providers import facebook_leads, razorpay, whatsapp
from .queue_health import health_snapshot
from .webhook_security import check_request

logger = logging.getLogger(__name__)

# The public browser form uses a signed, expiring submission ID and the existing abuse controls.
GENERIC_THANKS = "Thanks ? we've received your enquiry and will contact you soon."
GENERIC_PROBLEM = "We couldn't record your enquiry right now. Please call or WhatsApp us instead."
WEBSITE_FORM_SALT = "integrations.website-enquiry"


@csrf_exempt
@require_http_methods(["GET", "POST"])
@never_cache
def website_enquiry(request):
    if request.method == "GET":
        token = signing.dumps(
            {"id": uuid.uuid4().hex, "attribution": inbound.attribution_from(request.GET)},
            salt=WEBSITE_FORM_SALT,
        )
        return render(request, "integrations/website_enquiry_form.html", {"form": WebsiteEnquiryForm(), "token": token})

    ip = client_ip(request)
    if services.is_rate_limited(ip):
        return render(request, "integrations/website_enquiry_result.html", {"ok": False, "message": GENERIC_PROBLEM})
    services.record_attempt(ip)

    token = request.POST.get("submission_token", "")
    try:
        submission = signing.loads(token, salt=WEBSITE_FORM_SALT, max_age=7200)
    except signing.BadSignature:
        return render(request, "integrations/website_enquiry_result.html", {"ok": False, "message": GENERIC_PROBLEM})

    form = WebsiteEnquiryForm(request.POST)
    if not form.is_valid():
        return render(request, "integrations/website_enquiry_form.html", {"form": form, "token": token})
    try:
        inbound.intake_website(form.cleaned_data, event_id=submission["id"], attribution=submission["attribution"])
    except services.WebsiteIntakeError:
        return render(request, "integrations/website_enquiry_result.html", {"ok": False, "message": GENERIC_PROBLEM})
    return render(request, "integrations/website_enquiry_result.html", {"ok": True, "message": GENERIC_THANKS})


@csrf_exempt
@require_http_methods(["POST"])
def inbound_relay(request, provider):
    if provider not in inbound.RELAY_PROVIDERS:
        raise Http404
    refused = check_request(request, f"relay:{provider}", body_limit=inbound.MAX_BODY_BYTES)
    if refused is not None:
        return refused
    if request.content_type != "application/json":
        return HttpResponse(status=415)
    body = request.body
    if len(body) > inbound.MAX_BODY_BYTES:
        return HttpResponse(status=413)
    if not inbound.verify_relay(
        provider, body, request.headers.get("X-Inbound-Timestamp", ""), request.headers.get("X-Inbound-Signature", "")
    ):
        return HttpResponseForbidden("Invalid signature.")
    try:
        data = json.loads(body)
        if not inbound.valid_json_value(data):
            return HttpResponse(status=400)
        payload = inbound.validate_relay(data)
    except (ValueError, RecursionError, services.WebsiteIntakeError):
        return HttpResponse(status=400)
    try:
        # Keep the machine relay namespace distinct from browser form submission IDs.
        inbound.receive(provider, f"relay:{data['event_id']}", payload)
    except services.WebsiteIntakeError:
        return HttpResponseForbidden("Intake is disabled.")
    return HttpResponse("OK")


def _native_webhook(request, *, provider, token, adapter):
    refused = check_request(request, provider, body_limit=inbound.MAX_BODY_BYTES)
    if refused is not None:
        return refused
    if request.method == "GET":
        supplied = request.GET.get("hub.verify_token", "")
        if (
            request.GET.get("hub.mode") == "subscribe"
            and token
            and hmac.compare_digest(supplied.encode(), token.encode())
        ):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponseForbidden("Verification failed.")

    body = request.body
    if len(body) > inbound.MAX_BODY_BYTES:
        return HttpResponse(status=413)
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not signature.isascii() or not adapter.verify_signature(body, signature):
        return HttpResponseForbidden("Invalid signature.")
    if not inbound.enabled(provider, IntegrationSettings.current()):
        return HttpResponseForbidden("Intake is disabled.")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict) or not inbound.valid_json_value(payload):
            return HttpResponse(status=400)
        events = adapter.parse_webhook_payload(payload)
        if any(not inbound.valid_id(event["event_id"]) for event in events):
            return HttpResponse(status=400)
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return HttpResponse(status=400)
    for event in events:
        try:
            inbound.receive(provider, event["event_id"], event, defer=provider == Provider.FACEBOOK_LEADS)
        except services.WebsiteIntakeError:
            return HttpResponseForbidden("Intake is disabled.")
    return HttpResponse("OK")


@csrf_exempt
@require_http_methods(["GET", "POST"])
def whatsapp_webhook(request):
    return _native_webhook(request, provider=Provider.WHATSAPP, token=settings.WHATSAPP_VERIFY_TOKEN, adapter=whatsapp)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def facebook_leads_webhook(request):
    return _native_webhook(
        request, provider=Provider.FACEBOOK_LEADS, token=settings.META_VERIFY_TOKEN, adapter=facebook_leads
    )


@csrf_exempt
@require_http_methods(["POST"])
def razorpay_webhook(request):
    """Razorpay's webhook: POST only, ``X-Razorpay-Signature`` (HMAC-SHA256 of the raw body).
    Only a verified, previously-unseen ``payment_link.paid`` event ever touches the ledger;
    unsupported and malformed payloads are ignored."""
    refused = check_request(request, "razorpay", body_limit=inbound.MAX_BODY_BYTES)
    if refused is not None:
        return refused
    body = request.body
    if len(body) > inbound.MAX_BODY_BYTES:
        return HttpResponse(status=413)
    signature = request.headers.get("X-Razorpay-Signature", "")
    if not signature.isascii() or not razorpay.verify_webhook_signature(body, signature):
        return HttpResponseForbidden("Invalid signature.")

    try:
        payload = json.loads(body)
        if not inbound.valid_json_value(payload):
            return HttpResponse(status=400)
        parsed = razorpay.parse_webhook_event(payload)
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return HttpResponse(status=400)

    if parsed is None:
        return HttpResponse("OK")  # an event type this integration doesn't act on

    event, _is_new = services.record_inbound("razorpay", parsed["event_id"], parsed)
    try:
        services.process_razorpay_event(event.pk)
    except Exception:  # noqa: BLE001 - retain the signed event for owner review and provider retries
        logger.warning("Razorpay inbox row %s needs reconciliation.", event.pk)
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
        self.fields["website_intake_branch"].label = "Automated intake branch"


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
            "inbound_lead_errors": InboundEvent.objects.filter(
                provider__in=inbound.LEAD_PROVIDERS, status=InboundEvent.Status.FAILED
            ).order_by("-received_at")[:20],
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
def inbound_lead_retry(request, pk):
    event = get_object_or_404(InboundEvent, pk=pk, provider__in=inbound.LEAD_PROVIDERS)
    result = inbound.process_event(event.pk, retry_failed=True, request=request)
    if result.status == InboundEvent.Status.PROCESSED:
        messages.success(request, "Inbound enquiry processed.")
    elif result.status == InboundEvent.Status.RECEIVED:
        messages.success(request, "Inbound enquiry queued for processing.")
    else:
        messages.error(request, result.error or "The inbound enquiry is still pending.")
    return redirect("integrations:dashboard")


@owner_required
@require_http_methods(["POST"])
@transaction.atomic
def outbox_retry(request, pk):
    task = get_object_or_404(
        OutboundTask.objects.select_for_update(),
        pk=pk,
        status__in=[OutboundTask.Status.FAILED, OutboundTask.Status.NEEDS_ATTENTION],
    )
    if task.kind == REPLY_KIND or QueueReconciliation.objects.filter(task=task).exists():
        messages.error(request, "Use the relevant communication workflow to approve a new message.")
        return redirect("integrations:dashboard")
    if task.result.get("reservation_released"):
        raise Http404
    if task.provider == "tally" and task.result.get("xml_sha256"):
        messages.error(request, "Resolve the prepared Tally voucher by uploading its saved XML.")
        return redirect("integrations:accounting")
    if task.kind == "send_quotation" and request.POST.get("confirm_provider_checked") != "yes":
        messages.error(request, "Verify the provider outcome before retrying the quotation.")
        return redirect("integrations:queue_health")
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


class QueueReviewForm(forms.Form):
    evidence = forms.CharField(max_length=300, label="What did the provider show?")
    checked = forms.BooleanField(label="I checked the provider and approve closing local review without resending.")


@owner_required
@require_GET
def queue_health(request):
    held = (
        OutboundTask.objects.filter(
            kind__in=[REPLY_KIND, "send_quotation"],
            status=OutboundTask.Status.NEEDS_ATTENTION,
            reconciliation__isnull=True,
        )
        .defer("payload", "result")
        .order_by("updated_at")[:30]
    )
    reviews = (
        QueueReconciliation.objects.select_related("task", "reviewed_by")
        .defer(
            "task__payload",
            "task__result",
        )
        .order_by("-reviewed_at")[:20]
    )
    return render(
        request, "integrations/queue_health.html", {"health": health_snapshot(), "held": held, "reviews": reviews}
    )


@owner_required
@require_http_methods(["POST"])
def queue_reconcile(request, pk):
    form = QueueReviewForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Record provider evidence and explicitly confirm the review.")
        return redirect("integrations:queue_health")
    with transaction.atomic():
        task = get_object_or_404(
            OutboundTask.objects.select_for_update().defer("payload", "result"),
            pk=pk,
            status=OutboundTask.Status.NEEDS_ATTENTION,
            kind__in=[REPLY_KIND, "send_quotation"],
        )
        review, created = QueueReconciliation.objects.get_or_create(
            task=task,
            defaults={"evidence": form.cleaned_data["evidence"], "reviewed_by": request.user},
        )
        if created:
            from apps.audit.services import record_event

            record_event(
                request,
                "integrations.delivery_reviewed",
                target=review,
                changes={"task_id": task.pk, "provider": task.provider},
            )
    messages.success(request, "Provider review recorded.")
    return redirect("integrations:queue_health")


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
