from decimal import Decimal, InvalidOperation
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree as ET  # noqa: S405 - used only to build XML; imports use defusedxml

from defusedxml import ElementTree as safe_xml
from defusedxml.common import DefusedXmlException
from django.db import transaction

from apps.accounts.permissions import is_owner
from apps.audit.services import record_event

from ..accounting import enabled_profile, export_for_task, invoice_taxes
from ..adapters import NeedsAttention
from ..models import AccountingExport, OutboundTask

MAX_XML_BYTES = 128 * 1024


def _ledger_entries(export):
    invoice = export.invoice
    return {
        export.party: -invoice.total,
        export.mapping["sales_account"]: invoice.taxable_amount,
        **{export.mapping[key]: amount for key, amount in invoice_taxes(invoice).items() if amount},
    }


def voucher_xml(export):
    def child(parent, tag, value):
        node = ET.SubElement(parent, tag)
        node.text = value
        return node

    invoice = export.invoice
    root = ET.Element("ENVELOPE")
    child(ET.SubElement(root, "HEADER"), "TALLYREQUEST", "Import Data")
    body = ET.SubElement(ET.SubElement(root, "BODY"), "IMPORTDATA")
    description = ET.SubElement(body, "REQUESTDESC")
    child(description, "REPORTNAME", "Vouchers")
    child(ET.SubElement(description, "STATICVARIABLES"), "SVCURRENTCOMPANY", export.target)
    envelope = ET.SubElement(ET.SubElement(body, "REQUESTDATA"), "TALLYMESSAGE")
    remote_id = uuid5(NAMESPACE_URL, f"crm-accounting:tally:{export.target}:{invoice.number}")
    voucher = ET.SubElement(envelope, "VOUCHER", VCHTYPE="Sales", ACTION="Create", REMOTEID=str(remote_id))
    for tag, value in (
        ("DATE", invoice.issued_on.strftime("%Y%m%d")),
        ("VOUCHERTYPENAME", "Sales"),
        ("VOUCHERNUMBER", invoice.number),
        ("REFERENCE", invoice.number),
        ("PERSISTEDVIEW", "Accounting Voucher View"),
        ("ISINVOICE", "No"),
        ("PARTYLEDGERNAME", export.party),
    ):
        child(voucher, tag, value)
    for ledger, amount in _ledger_entries(export).items():
        entry = ET.SubElement(voucher, "LEDGERENTRIES.LIST")
        child(entry, "LEDGERNAME", ledger)
        child(entry, "ISDEEMEDPOSITIVE", "Yes" if amount < 0 else "No")
        if ledger == export.party:
            child(entry, "ISPARTYLEDGER", "Yes")
        child(entry, "AMOUNT", f"{amount:.2f}")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def prepare(task):
    export = export_for_task(task)
    content = voucher_xml(export)
    return "", {"xml_sha256": sha256(content).hexdigest()}


def _match_voucher(export, content):
    if len(content) > MAX_XML_BYTES or not content:
        raise NeedsAttention("Upload one Tally voucher XML file up to 128 KiB.")
    try:
        root = safe_xml.fromstring(content, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (ET.ParseError, DefusedXmlException, ValueError, LookupError):
        raise NeedsAttention("The Tally result is not valid bounded voucher XML.") from None
    vouchers = list(root.iter("VOUCHER"))
    if len(vouchers) != 1:
        raise NeedsAttention("Import a Tally export containing exactly one saved Sales voucher.")
    voucher = vouchers[0]
    invoice = export.invoice
    companies = {node.text for node in root.iter("SVCURRENTCOMPANY") if node.text}
    master_id = (voucher.findtext("MASTERID") or "").strip()
    if (
        (companies and companies != {export.target})
        or bool(voucher.get("ACTION"))
        or not master_id.isascii()
        or not master_id.isdecimal()
        or len(master_id) > 30
        or int(master_id) <= 0
        or voucher.findtext("ISCANCELLED", "").strip().casefold() == "yes"
        or voucher.findtext("ISOPTIONAL", "").strip().casefold() == "yes"
        or (voucher.findtext("VOUCHERTYPENAME") or voucher.get("VCHTYPE")) != "Sales"
        or voucher.findtext("VOUCHERNUMBER") != invoice.number
        or voucher.findtext("REFERENCE") not in (None, "", invoice.number)
        or voucher.findtext("DATE") != invoice.issued_on.strftime("%Y%m%d")
        or voucher.findtext("PARTYLEDGERNAME") != export.party
    ):
        raise NeedsAttention("The saved Tally voucher does not match the queued invoice identity or company.")
    entries = {}
    try:
        for entry in voucher:
            if entry.tag not in ("ALLLEDGERENTRIES.LIST", "LEDGERENTRIES.LIST"):
                continue
            name = entry.findtext("LEDGERNAME")
            amount = Decimal(entry.findtext("AMOUNT") or "")
            if not name or name in entries or not amount.is_finite():
                raise InvalidOperation
            entries[name] = amount
    except InvalidOperation:
        raise NeedsAttention("The saved voucher contains invalid or duplicate ledger entries.") from None
    if entries != _ledger_entries(export):
        raise NeedsAttention("The saved Tally voucher's ledger entries do not match the queued invoice.")
    return master_id


def reconcile(request, export, content):
    if not is_owner(request.user) or export.provider != "tally":
        raise NeedsAttention("Only an owner can reconcile a Tally export.")
    enabled_profile("tally")
    conflict = None
    with transaction.atomic():
        export = AccountingExport.objects.select_related("invoice__lead__branch").get(pk=export.pk)
        task = OutboundTask.objects.select_for_update().get(pk=export.task_id)
        if not task.result.get("xml_sha256") or task.status not in (
            OutboundTask.Status.SENT,
            OutboundTask.Status.NEEDS_ATTENTION,
        ):
            raise NeedsAttention("Wait for the outbox to prepare this Tally export.")
        try:
            master_id = _match_voucher(export, content)
        except NeedsAttention as exc:
            conflict = exc
            if not task.result.get("reconciled"):
                task.status = OutboundTask.Status.NEEDS_ATTENTION
                task.last_error = str(exc)
                task.save(update_fields=["status", "last_error", "updated_at"])
        else:
            if task.result.get("reconciled"):
                if task.provider_reference == master_id:
                    if task.status == OutboundTask.Status.NEEDS_ATTENTION:
                        task.mark_sent(master_id)
                        record_event(
                            request, "accounting.tally_reverified", target=export, branch=export.invoice.lead.branch
                        )
                    return False
                conflict = NeedsAttention(
                    "A second Tally master ID matched this invoice. Review for duplicate vouchers."
                )
                task.status = OutboundTask.Status.NEEDS_ATTENTION
                task.last_error = str(conflict)
                task.save(update_fields=["status", "last_error", "updated_at"])
            else:
                task.mark_sent(
                    master_id, {**task.result, "reconciled": True, "evidence_sha256": sha256(content).hexdigest()}
                )
                record_event(request, "accounting.tally_reconciled", target=export, branch=export.invoice.lead.branch)
    if conflict:
        raise conflict
    return True
