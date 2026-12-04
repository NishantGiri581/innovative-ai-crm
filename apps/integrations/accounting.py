import re
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from apps.accounts.permissions import is_owner
from apps.audit.services import record_event
from apps.leads.models import Lead
from apps.organizations.gst import UTGST_CODES
from apps.travel.models import TravelInvoice

from .adapters import NeedsAttention, NotConfigured
from .models import ACCOUNTING_PROVIDERS, AccountingExport, AccountingProfile, OutboundTask, Provider
from .services import enqueue_outbound

EXPORT_KIND = "export_sales_invoice"
PROVIDERS = dict(ACCOUNTING_PROVIDERS)
TALLY_MAPPING = ("company", "sales_account", "cgst", "sgst", "utgst", "igst")
ZOHO_MAPPING = ("sales_account", "service_item", "local_tax", "ut_tax", "inter_tax")


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,30}", value) is not None


def valid_ledger(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 150
        and value == value.strip()
        and all(
            ord(char) >= 32 and not 0xD800 <= ord(char) <= 0xDFFF and ord(char) not in {0xFFFE, 0xFFFF}
            for char in value
        )
    )


def is_eligible(invoice):
    lead = invoice.lead
    deal = getattr(lead, "deal", None)
    booking = getattr(deal, "booking", None)
    return (
        lead.pipeline.is_travel
        and lead.status != Lead.Status.LOST
        and not hasattr(lead, "travel_cancellation")
        and (deal is None or deal.is_active)
        and (booking is None or booking.status != "cancelled")
        and invoice.currency == "INR"
        and invoice.total > 0
    )


def enabled_profile(provider):
    profile = AccountingProfile.objects.filter(provider=provider, enabled=True).first()
    if profile is None:
        raise NotConfigured("Enable and configure this accounting provider first.")
    return profile


def invoice_taxes(invoice):
    return {
        "cgst": invoice.cgst,
        "utgst" if invoice.place_of_supply in UTGST_CODES else "sgst": invoice.sgst,
        "igst": invoice.igst,
    }


def zoho_tax_key(invoice):
    if invoice.igst:
        return "inter_tax"
    if invoice.cgst:
        return "ut_tax" if invoice.place_of_supply in UTGST_CODES else "local_tax"
    return ""


def _validated_mapping(profile, invoice, party):
    mapping = profile.mapping
    if not isinstance(mapping, dict):
        raise NeedsAttention("The accounting mappings are invalid.")
    if invoice.gst_rate:
        try:
            rate = Decimal(str(mapping.get("gst_rate")))
        except InvalidOperation:
            rate = None
        if rate != invoice.gst_rate:
            raise NeedsAttention("The configured accounting GST rate does not match the issued invoice.")
    if profile.provider == Provider.TALLY:
        letters = ["sales_account", *(key for key, amount in invoice_taxes(invoice).items() if amount)]
        ledger_values = [party, *(mapping.get(key) for key in letters)]
        if not valid_ledger(mapping.get("company")) or not all(map(valid_ledger, ledger_values)):
            raise NeedsAttention("Map the Tally company, party, sales and applicable tax ledgers.")
        if len({value.casefold() for value in ledger_values}) != len(ledger_values):
            raise NeedsAttention("Tally party, sales and tax ledgers must be distinct.")
        keys = TALLY_MAPPING
    else:
        tax = zoho_tax_key(invoice)
        identifiers = [party, mapping.get("sales_account"), mapping.get("service_item")]
        if tax:
            identifiers.append(mapping.get(tax))
        if not all(map(valid_id, identifiers)):
            raise NeedsAttention("Set the Zoho Books contact, sales account, item and applicable tax IDs.")
        keys = ZOHO_MAPPING
    # Only known fields enter the export snapshot, which is separate from the task payload.
    return {key: mapping[key] for key in (*keys, "gst_rate") if key in mapping and mapping[key]}


@transaction.atomic
def queue_export(request, invoice_id, provider, party, *, remap=False):
    if not is_owner(request.user) or provider not in PROVIDERS:
        raise NeedsAttention("Accounting exports require an owner and a supported provider.")
    lead_id = TravelInvoice.objects.values_list("lead_id", flat=True).get(pk=invoice_id)
    Lead.objects.select_for_update().get(pk=lead_id)
    invoice = TravelInvoice.objects.select_related("lead__branch", "lead__pipeline", "lead__deal__booking").get(
        pk=invoice_id
    )
    existing = AccountingExport.objects.filter(invoice=invoice, provider=provider).first()
    if existing and not remap:
        if existing.party != party:
            raise NeedsAttention("The export is already queued with a different party mapping.")
        return existing
    if not is_eligible(invoice):
        raise NeedsAttention("Only active issued INR travel invoices can be exported.")
    profile = enabled_profile(provider)
    snapshot = _validated_mapping(profile, invoice, party)
    if provider == Provider.ZOHO_BOOKS:
        from .providers import zoho_books

        target = zoho_books.organization()
        zoho_books.validate_place(invoice)
    else:
        target = snapshot["company"]
    if existing:
        task = OutboundTask.objects.select_for_update().get(pk=existing.task_id)
        if (
            task.status
            not in {OutboundTask.Status.QUEUED, OutboundTask.Status.FAILED, OutboundTask.Status.NEEDS_ATTENTION}
            or {"xml_sha256", "write_attempted", "reconciled"}.intersection(task.result)
            or target != existing.target
        ):
            raise NeedsAttention(
                "This export may have left the CRM or changed destination. Review it before remapping."
            )
        existing.party, existing.mapping = party, snapshot
        existing.save(update_fields=["party", "mapping"])
        task.status = OutboundTask.Status.QUEUED
        task.last_error = ""
        task.attempts = 0
        task.next_attempt_at = timezone.now()
        task.save(update_fields=["status", "last_error", "attempts", "next_attempt_at", "updated_at"])
        record_event(request, "accounting.export_remapped", target=existing, branch=invoice.lead.branch)
        return existing
    task = enqueue_outbound(
        provider, EXPORT_KIND, {}, idempotency_key=f"accounting:{provider}:invoice:{invoice.pk}", related=invoice
    )
    export = AccountingExport.objects.create(
        task=task,
        invoice=invoice,
        provider=provider,
        target=target,
        party=party,
        mapping=snapshot,
        queued_by=request.user,
    )
    record_event(
        request,
        "accounting.export_queued",
        target=export,
        branch=invoice.lead.branch,
        changes={"invoice_id": invoice.pk, "provider": provider},
    )
    return export


def export_for_task(task):
    if task.kind != EXPORT_KIND:
        raise NotConfigured("This accounting task type is unsupported.")
    enabled_profile(task.provider)
    export = (
        AccountingExport.objects.select_related("invoice__lead__pipeline", "invoice__lead__deal__booking")
        .filter(task=task, provider=task.provider)
        .first()
    )
    if export is None:
        raise NeedsAttention("The accounting export snapshot is missing.")
    if not is_eligible(export.invoice):
        raise NeedsAttention("The invoice is no longer active. Review any external accounting entry.")
    return export
