from hashlib import sha256

from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.permissions import owner_required
from apps.audit.services import record_event
from apps.travel.models import TravelInvoice

from . import accounting
from .adapters import NeedsAttention, NotConfigured
from .models import AccountingExport, AccountingProfile, OutboundTask, Provider
from .providers import tally

LABELS = {
    "company": "Tally company",
    "sales_account": "Sales account",
    "service_item": "Zoho Books item ID",
    "cgst": "Output CGST ledger",
    "sgst": "Output SGST ledger",
    "utgst": "Output UTGST ledger",
    "igst": "Output IGST ledger",
    "local_tax": "CGST + SGST tax group ID",
    "ut_tax": "CGST + UTGST tax group ID",
    "inter_tax": "IGST tax ID",
}


class MappingForm(forms.Form):
    enabled = forms.BooleanField(required=False)
    gst_rate = forms.DecimalField(
        label="Mapped GST rate (%)", min_value=0, max_value=100, max_digits=5, decimal_places=2, required=False
    )

    def __init__(self, *args, provider, **kwargs):
        super().__init__(*args, **kwargs)
        self.provider = provider
        tally_provider = provider == Provider.TALLY
        keys = accounting.TALLY_MAPPING if tally_provider else accounting.ZOHO_MAPPING
        for key in keys:
            self.fields[key] = forms.CharField(
                max_length=150 if tally_provider else 30, label=LABELS[key], required=False
            )
        if not tally_provider:
            self.fields["sales_account"].label = "Zoho Books sales account ID"

    def clean(self):
        data = super().clean()
        tally_provider = self.provider == Provider.TALLY
        required = ("company", "sales_account") if tally_provider else ("sales_account", "service_item")
        validator = accounting.valid_ledger if tally_provider else accounting.valid_id
        for key, value in list(data.items()):
            if key not in LABELS:
                continue
            if value and not validator(value):
                self.add_error(key, "Enter a valid existing ledger name or provider record ID.")
            if data.get("enabled") and key in required and not value:
                self.add_error(key, "Map this field before enabling the integration.")
        return data


@never_cache
@owner_required
@require_GET
def dashboard(request):
    exports = AccountingExport.objects.select_related("invoice", "task")
    selected = forms.IntegerField(required=False, min_value=1, max_value=9223372036854775807)
    try:
        invoice_id = selected.clean(request.GET.get("invoice"))
    except forms.ValidationError as exc:
        raise Http404 from exc
    invoices = TravelInvoice.objects.select_related(
        "lead__pipeline", "lead__deal__booking", "lead__travel_cancellation"
    )
    if invoice_id:
        invoices = invoices.filter(pk=invoice_id)
        exports = exports.filter(invoice_id=invoice_id)
    return render(
        request,
        "integrations/accounting.html",
        {
            "providers": accounting.PROVIDERS.items(),
            "enabled": set(AccountingProfile.objects.filter(enabled=True).values_list("provider", flat=True)),
            "invoices": [invoice for invoice in invoices.order_by("-id")[:30] if accounting.is_eligible(invoice)],
            "exports": exports[:50],
        },
    )


@never_cache
@owner_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
def settings_view(request, provider):
    if provider not in accounting.PROVIDERS:
        raise Http404
    profile = AccountingProfile.objects.filter(provider=provider).first()
    initial = {**profile.mapping, "enabled": profile.enabled} if profile else {}
    form = MappingForm(request.POST if request.method == "POST" else None, initial=initial, provider=provider)
    if request.method == "POST" and form.is_valid():
        enabled = form.cleaned_data["enabled"]
        mapping = {
            key: str(value)
            for key, value in form.cleaned_data.items()
            if value is not None and value != "" and key != "enabled"
        }
        with transaction.atomic():
            profile, _ = AccountingProfile.objects.update_or_create(
                provider=provider, defaults={"enabled": enabled, "mapping": mapping}
            )
            record_event(request, "accounting.profile_saved", target=profile, changes={"enabled": enabled})
        messages.success(request, "Accounting mapping saved.")
        return redirect("integrations:accounting")
    return render(
        request,
        "integrations/accounting_settings.html",
        {
            "form": form,
            "provider_name": accounting.PROVIDERS[provider],
        },
    )


@never_cache
@owner_required
@require_POST
@sensitive_post_parameters("party")
def queue(request, invoice_id, provider):
    get_object_or_404(TravelInvoice.objects.only("id"), pk=invoice_id)
    if provider not in accounting.PROVIDERS:
        raise Http404
    try:
        accounting.queue_export(
            request,
            invoice_id,
            provider,
            request.POST.get("party", "").strip(),
            remap=request.POST.get("remap") == "on",
        )
    except (NeedsAttention, NotConfigured) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Invoice export queued.")
    return redirect(f"{reverse('integrations:accounting')}?invoice={invoice_id}")


@never_cache
@owner_required
@require_GET
def download(request, pk):
    export = get_object_or_404(
        AccountingExport.objects.select_related("invoice__lead__pipeline", "invoice__lead__deal__booking", "task"),
        pk=pk,
        provider=Provider.TALLY,
    )
    task = export.task
    if (
        not AccountingProfile.objects.filter(provider=Provider.TALLY, enabled=True).exists()
        or task.status != OutboundTask.Status.SENT
        or task.result.get("reconciled")
        or not accounting.is_eligible(export.invoice)
    ):
        raise Http404
    content = tally.voucher_xml(export)
    if sha256(content).hexdigest() != task.result.get("xml_sha256"):
        raise Http404
    response = HttpResponse(content, content_type="application/xml")
    response["Content-Disposition"] = f'attachment; filename="{export.invoice.number}-tally.xml"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@never_cache
@owner_required
@require_POST
@sensitive_post_parameters()
@sensitive_variables()
def import_voucher(request, pk):
    export = get_object_or_404(AccountingExport, pk=pk, provider=Provider.TALLY)
    uploads = request.FILES.getlist("file")
    if request.POST.get("verified_company") != "on" or len(uploads) != 1:
        messages.error(request, "Confirm the Tally company and choose one saved voucher XML.")
    else:
        try:
            changed = tally.reconcile(request, export, uploads[0].read(tally.MAX_XML_BYTES + 1))
        except (NeedsAttention, NotConfigured) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request, "Tally voucher reconciled." if changed else "Tally voucher was already reconciled."
            )
    return redirect(f"{reverse('integrations:accounting')}?invoice={export.invoice_id}")


import_voucher.private_upload_limit = tally.MAX_XML_BYTES + 16 * 1024
