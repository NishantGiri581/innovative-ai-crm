import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.integrations.models import OutboundTask
from apps.travel.tests.test_billing import bill as bill
from apps.travel.tests.test_billing import issue
from apps.travel.tests.test_hotel_reservations import hotel_trip as hotel_trip

pytestmark = pytest.mark.django_db


@pytest.fixture
def issued(client, bill):
    from apps.travel.models import TravelInvoice

    client.force_login(bill["owner"])
    assert issue(client, bill).status_code == 302
    return TravelInvoice.objects.get()


def run_worker():
    from io import StringIO

    call_command("process_outbox", stdout=StringIO())


def enqueue(client, invoice, provider, party="Trade Receivables"):
    return client.post(reverse("integrations:accounting_queue", args=[invoice.pk, provider]), {"party": party})


def test_disabled_by_default_and_owner_only(client, issued, bill):
    assert enqueue(client, issued, "tally").status_code == 302
    assert not OutboundTask.objects.exists()
    client.force_login(bill["manager_a"])
    assert enqueue(client, issued, "tally").status_code == 403
    assert client.get(reverse("integrations:accounting")).status_code == 403


def test_tally_file_is_queued_and_import_checks_exact_voucher(client, issued, bill):
    from apps.integrations.models import AccountingExport, AccountingProfile

    AccountingProfile.objects.create(
        provider="tally",
        enabled=True,
        mapping={
            "company": "Synthetic Company",
            "sales_account": "Travel Sales",
            "gst_rate": "18.00",
            "cgst": "Output CGST",
            "sgst": "Output SGST",
        },
    )
    for _ in range(2):
        assert enqueue(client, issued, "tally").status_code == 302
    export = AccountingExport.objects.get()
    assert export.task.status == "queued" and export.task.payload == {}
    run_worker()
    download = reverse("integrations:accounting_xml", args=[export.pk])
    response = client.get(download)
    assert response.status_code == 200 and b"Output CGST" in response.content and b"11800.00" in response.content
    assert "no-store" in response["Cache-Control"]
    result = (
        response.content.replace(b"LEDGERENTRIES.LIST", b"ALLLEDGERENTRIES.LIST")
        .replace(b' ACTION="Create"', b"")
        .replace(b"</VOUCHER>", b"<MASTERID>42</MASTERID></VOUCHER>")
    )
    url = reverse("integrations:accounting_import", args=[export.pk])

    def upload(content):
        return client.post(url, {"file": SimpleUploadedFile("voucher.xml", content), "verified_company": "on"})

    assert upload(result.replace(b"900.00", b"900.01", 1)).status_code == 302
    export.task.refresh_from_db()
    assert export.task.status == "needs_attention"
    assert upload(b'<!DOCTYPE VOUCHER [<!ENTITY example "sample">]><VOUCHER/>').status_code == 302
    for _ in range(2):
        assert upload(result).status_code == 302
    export.task.refresh_from_db()
    assert export.task.status == "sent" and export.task.result["reconciled"] is True
    assert export.task.provider_reference == "42"
    assert AuditEvent.objects.filter(action="accounting.tally_reconciled").count() == 1
    assert upload(result.replace(b"<MASTERID>42", b"<MASTERID>43")).status_code == 302
    export.task.refresh_from_db()
    assert export.task.status == "needs_attention" and export.task.provider_reference == "42"
    assert upload(result).status_code == 302
    export.task.refresh_from_db()
    assert export.task.status == "sent" and export.task.provider_reference == "42"
    assert AuditEvent.objects.filter(action="accounting.tally_reconciled").count() == 1


@pytest.fixture
def zoho_profile(settings):
    from apps.integrations.models import AccountingProfile

    settings.ZOHO_BOOKS_ENABLED = True
    settings.ZOHO_BOOKS_CLIENT_ID = "mock-client"
    settings.ZOHO_BOOKS_CLIENT_SECRET = "mock-secret"
    settings.ZOHO_BOOKS_REFRESH_TOKEN = "mock-refresh"
    settings.ZOHO_BOOKS_ORGANIZATION_ID = "10001"
    return AccountingProfile.objects.create(
        provider="zoho_books",
        enabled=True,
        mapping={
            "sales_account": "10002",
            "service_item": "10003",
            "gst_rate": "18.00",
            "local_tax": "10004",
        },
    )


@pytest.mark.parametrize("outcome", ["draft_found", "draft_missing", "draft_created"])
def test_zoho_write_marker_prevents_duplicate_creates(client, issued, zoho_profile, monkeypatch, outcome):
    from apps.integrations.models import AccountingExport
    from apps.integrations.providers import zoho_books

    assert enqueue(client, issued, "zoho_books", party="10005").status_code == 302
    export = AccountingExport.objects.get()
    calls = []
    created = {}

    def mock(url, *, data=None, token=None):
        calls.append((url, data))
        if "oauth/v2/token" in url:
            return {"access_token": "mock-access", "api_domain": "https://www.zohoapis.in"}
        if "/items/10003?" in url:
            return {"code": 0, "item": {"item_id": "10003", "account_id": "10002", "status": "active"}}
        if "/invoices/20000?" in url:
            return {"code": 0, "invoice": created}
        if data is None:
            return {"code": 0, "invoices": [created] if created else [], "page_context": {"has_more_page": False}}
        assert "send=false" in url and "ignore_auto_number_generation=true" in url
        assert data["reference_number"] == issued.number and data["line_items"][0]["tax_id"] == "10004"
        if outcome != "draft_missing":
            created.update(
                data,
                invoice_id="20000",
                currency_code="INR",
                status="draft",
                total="11800.00",
                sub_total="10000.00",
                tax_total="1800.00",
            )
        if outcome == "draft_created":
            return {"code": 0, "invoice": created}
        raise TimeoutError("Synthetic timeout containing mock-secret")

    monkeypatch.setattr(zoho_books, "_request_json", mock)
    run_worker()
    export.task.refresh_from_db()
    assert export.task.result["write_attempted"]
    if outcome != "draft_created":
        assert export.task.status == "needs_attention" and "mock-secret" not in export.task.last_error
        assert client.post(reverse("integrations:outbox_retry", args=[export.task_id])).status_code == 302
        run_worker()
        export.task.refresh_from_db()
    if outcome == "draft_missing":
        assert export.task.status == "needs_attention" and not export.task.provider_reference
    else:
        assert export.task.status == "sent" and export.task.provider_reference == "20000"
    assert sum("/invoices?" in url and data is not None for url, data in calls) == 1


def test_zoho_wrong_account_never_creates_an_invoice(client, issued, zoho_profile, monkeypatch):
    from apps.integrations.providers import zoho_books

    assert enqueue(client, issued, "zoho_books", party="10005").status_code == 302

    def mock(url, *, data=None, token=None):
        if "oauth/v2/token" in url:
            return {"access_token": "mock-access", "api_domain": "https://www.zohoapis.in"}
        assert "/items/10003?" in url and data is None
        return {"code": 0, "item": {"item_id": "10003", "account_id": "99999", "status": "active"}}

    monkeypatch.setattr(zoho_books, "_request_json", mock)
    run_worker()
    task = OutboundTask.objects.get()
    assert task.status == "needs_attention" and "account" in task.last_error
    assert not task.result.get("write_attempted")


def test_can_remap_queued_tally_but_not_a_prepared_file(client, issued, bill):
    from apps.integrations.models import AccountingExport, AccountingProfile

    profile = AccountingProfile.objects.create(
        provider="tally",
        enabled=True,
        mapping={
            "company": "Synthetic Company",
            "sales_account": "Travel Sales",
            "gst_rate": "18.00",
            "cgst": "Output CGST",
            "sgst": "Output SGST",
        },
    )
    enqueue(client, issued, "tally", party="Old Party")
    profile.mapping["sales_account"] = "Corrected Sales"
    profile.save(update_fields=["mapping"])
    url = reverse("integrations:accounting_queue", args=[issued.pk, "tally"])
    client.post(url, {"party": "New Party", "remap": "on"})
    run_worker()
    client.post(url, {"party": "Another Party", "remap": "on"})
    export = AccountingExport.objects.get()
    assert export.party == "New Party" and export.mapping["sales_account"] == "Corrected Sales"
    assert AuditEvent.objects.filter(action="accounting.export_remapped").count() == 1
    assert OutboundTask.objects.count() == 1


def test_zoho_changed_organization_is_held_before_request(client, issued, zoho_profile, settings, monkeypatch):
    from apps.integrations.providers import zoho_books

    enqueue(client, issued, "zoho_books", party="10005")
    settings.ZOHO_BOOKS_ORGANIZATION_ID = "99999"

    def no_network(*args, **kwargs):
        pytest.fail("The export must never contact a newly configured organization.")

    monkeypatch.setattr(zoho_books, "_request_json", no_network)
    run_worker()
    task = OutboundTask.objects.get()
    assert task.status == "needs_attention" and "organization changed" in task.last_error


def test_cancellation_during_zoho_lookup_prevents_create(client, issued, zoho_profile, monkeypatch):
    from apps.integrations.providers import zoho_books
    from apps.leads.models import Lead

    enqueue(client, issued, "zoho_books", party="10005")

    def mock(url, *, data=None, token=None):
        if "oauth/v2/token" in url:
            return {"access_token": "mock-access", "api_domain": "https://www.zohoapis.in"}
        if "/items/10003?" in url:
            return {"code": 0, "item": {"item_id": "10003", "account_id": "10002", "status": "active"}}
        assert data is None
        closed = issued.lead.pipeline.stages.get(kind=Lead.Status.LOST)
        from django.utils import timezone

        Lead.objects.filter(pk=issued.lead_id).update(status=Lead.Status.LOST, stage=closed, closed_at=timezone.now())
        return {"code": 0, "invoices": [], "page_context": {"has_more_page": False}}

    monkeypatch.setattr(zoho_books, "_request_json", mock)
    run_worker()
    task = OutboundTask.objects.get()
    assert task.status == "needs_attention" and not task.result.get("write_attempted")


def test_owner_can_configure_and_view_accounting_without_network(client, issued):
    from apps.integrations.models import AccountingProfile

    url = reverse("integrations:accounting_settings", args=["tally"])
    assert client.get(url).status_code == 200
    assert client.post(url, {"enabled": "on", "company": "Synthetic Company"}).status_code == 200
    assert not AccountingProfile.objects.exists()
    response = client.post(
        url, {"enabled": "on", "company": "Synthetic Company", "sales_account": "Travel Sales"}, follow=True
    )
    assert response.status_code == 200 and b"Queue Tally export" in response.content
    assert AccountingProfile.objects.get().enabled
