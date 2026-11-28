"""Views: the public website enquiry endpoint, and the owner-only Integrations screen that shows
queue health (durable outbox/inbox) and lets the owner turn an integration on and configure it."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.permissions import owner_required
from apps.accounts.throttle import client_ip
from apps.organizations.models import Branch

from . import services
from .forms import WebsiteEnquiryForm
from .models import InboundEvent, IntegrationSettings, OutboundTask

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


class IntegrationSettingsForm(forms.ModelForm):
    class Meta:
        model = IntegrationSettings
        fields = ["website_enabled", "website_intake_branch"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["website_intake_branch"].queryset = Branch.objects.filter(is_active=True)
        self.fields["website_intake_branch"].required = False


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
    return render(
        request,
        "integrations/dashboard.html",
        {
            "settings_form": IntegrationSettingsForm(instance=settings_row),
            "outbox_rows": outbox_rows,
            "inbox_rows": inbox_rows,
            "recent_errors": recent_errors,
            "public_form_url": request.build_absolute_uri("/public/enquiry/"),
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
    task = get_object_or_404(OutboundTask, pk=pk)
    task.status = OutboundTask.Status.QUEUED
    task.attempts = 0
    task.last_error = ""
    task.next_attempt_at = timezone.now()
    task.save(update_fields=["status", "attempts", "last_error", "next_attempt_at", "updated_at"])
    messages.success(request, f"Queued {task.get_provider_display()} task for retry.")
    return redirect("integrations:dashboard")
