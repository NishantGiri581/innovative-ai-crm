"""Email (apps.integrations.providers.email): Django's own SMTP backend, captured by Django's
test email backend (django.core.mail.outbox) — no real SMTP connection is ever made here."""

from __future__ import annotations

import datetime as dt
import zlib
from decimal import Decimal

import pytest
from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from apps.integrations import adapters, services
from apps.integrations.models import OutboundTask
from apps.integrations.providers import email as email_provider
from apps.travel.models import Quotation, TravelEnquiry
from conftest import make_customer, make_lead


@pytest.fixture
def configured(settings):
    settings.EMAIL_HOST = "smtp.example.com"
    settings.EMAIL_HOST_USER = "crm@example.com"
    settings.EMAIL_HOST_PASSWORD = "app-password"  # noqa: S105 - test fixture value
    settings.DEFAULT_FROM_EMAIL = "crm@example.com"


@pytest.mark.django_db
def test_send_raises_not_configured_without_credentials():
    task = services.enqueue_outbound("email", "k", {"to": ["x@example.com"], "subject": "s"}, idempotency_key="a")
    with pytest.raises(adapters.NotConfigured):
        email_provider.send(task)


@pytest.mark.django_db
def test_send_delivers_subject_and_body(configured):
    task = services.enqueue_outbound(
        "email",
        "k",
        {"to": ["customer@example.com"], "subject": "Your quotation", "body": "See attached."},
        idempotency_key="b",
    )
    reference = email_provider.send(task)
    assert len(mail.outbox) == 1
    sent = mail.outbox[0]
    assert sent.to == ["customer@example.com"]
    assert sent.subject == "Your quotation"
    assert sent.from_email == "crm@example.com"
    assert reference  # a Message-ID was generated and returned


@pytest.mark.django_db
def test_send_attaches_the_explicit_quotation_version(configured, org, travel_pipeline):
    customer = make_customer(
        "Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"], email="priya@example.com"
    )
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    shared = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.SHARED,
        created_by=org["sales_a"],
    )
    Quotation.objects.create(
        lead=lead,
        version=2,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("99000"),
        discount=Decimal("0"),
        tax=Decimal("0"),
        grand_total=Decimal("99000"),
        status=Quotation.Status.DRAFT,
        created_by=org["sales_a"],
    )
    task = services.enqueue_outbound(
        "email",
        "send_quotation",
        {
            "to": ["priya@example.com"],
            "subject": "s",
            "body": "b",
            "lead_id": lead.pk,
            "quotation_id": shared.pk,
            "quotation_version": shared.version,
        },
        idempotency_key="c",
    )
    email_provider.send(task)
    sent = mail.outbox[0]
    assert len(sent.attachments) == 1
    filename, content, mimetype = sent.attachments[0]
    assert filename == f"quotation-{lead.pk}-v1.pdf"
    assert mimetype == "application/pdf"
    assert content.startswith(b"%PDF")
    stream = content.split(b"stream\n", 1)[1].split(b"\nendstream", 1)[0]
    rendered = zlib.decompress(stream).decode("latin-1")
    assert "11800" in rendered
    assert "99000" not in rendered


@pytest.mark.django_db
def test_email_provider_rejects_a_draft_quotation_task(configured, org, travel_pipeline):
    customer = make_customer(
        "Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"], email="priya@example.com"
    )
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    quotation = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.DRAFT,
        created_by=org["sales_a"],
    )
    task = services.enqueue_outbound(
        "email",
        "send_quotation",
        {
            "to": ["priya@example.com"],
            "subject": "s",
            "body": "b",
            "lead_id": lead.pk,
            "quotation_id": quotation.pk,
            "quotation_version": quotation.version,
        },
        idempotency_key="draft-quotation-email",
    )
    with pytest.raises(ValueError, match="Only a shared or accepted"):
        email_provider.send(task)
    assert not mail.outbox


@pytest.mark.django_db
def test_process_outbox_sends_email_when_configured(configured):
    services.enqueue_outbound("email", "k", {"to": ["x@example.com"], "subject": "s", "body": "b"}, idempotency_key="d")
    call_command("process_outbox")
    assert len(mail.outbox) == 1
    task = OutboundTask.objects.get(idempotency_key="d")
    assert task.status == OutboundTask.Status.SENT
    assert task.provider_reference  # the Message-ID


@pytest.mark.django_db
def test_enqueue_quotation_email_is_idempotent_until_the_quote_changes(org, travel_pipeline):
    customer = make_customer(
        "Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"], email="priya@example.com"
    )
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    quotation = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.SHARED,
        created_by=org["sales_a"],
    )
    task1 = services.enqueue_quotation_email(lead, quotation.pk)
    task2 = services.enqueue_quotation_email(lead, quotation.pk)
    assert task1.pk == task2.pk
    assert OutboundTask.objects.filter(provider="email").count() == 1


# ------------------------------------------------------------------ lead-detail views


@pytest.mark.django_db
def test_quotation_pdf_download_is_scoped_like_any_other_lead_page(login, org, travel_pipeline):
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)

    client = login(org["sales_b"])  # a different branch's salesperson
    assert client.get(reverse("integrations:quotation_pdf", args=[lead.pk])).status_code == 404

    client = login(org["sales_a"])
    response = client.get(reverse("integrations:quotation_pdf", args=[lead.pk]))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")


@pytest.mark.django_db
def test_quotation_pdf_download_uses_the_selected_version(login, org, travel_pipeline):
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    first = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.SHARED,
        created_by=org["sales_a"],
    )
    Quotation.objects.create(
        lead=lead,
        version=2,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("99000"),
        discount=Decimal("0"),
        tax=Decimal("0"),
        grand_total=Decimal("99000"),
        status=Quotation.Status.DRAFT,
        created_by=org["sales_a"],
    )
    client = login(org["sales_a"])
    response = client.get(
        reverse("integrations:quotation_pdf", args=[lead.pk]),
        {"quotation": first.pk},
    )
    assert response.status_code == 200
    assert response["Content-Disposition"] == f'attachment; filename="quotation-{lead.pk}-v1.pdf"'
    stream = response.content.split(b"stream\n", 1)[1].split(b"\nendstream", 1)[0]
    rendered = zlib.decompress(stream).decode("latin-1")
    assert "11800" in rendered
    assert "99000" not in rendered


@pytest.mark.django_db
def test_email_quotation_button_queues_a_task(login, org, travel_pipeline, configured):
    customer = make_customer(
        "Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"], email="priya@example.com"
    )
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    quotation = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.SHARED,
        created_by=org["sales_a"],
    )
    client = login(org["sales_a"])
    response = client.post(
        reverse("integrations:email_quotation", args=[lead.pk]),
        {"quotation_id": quotation.pk},
    )
    assert response.status_code == 302
    assert OutboundTask.objects.filter(provider="email", content_type__model="lead", object_id=lead.pk).exists()


@pytest.mark.django_db
def test_email_quotation_refuses_draft_versions(login, org, travel_pipeline):
    customer = make_customer(
        "Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"], email="priya@example.com"
    )
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    quotation = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.DRAFT,
        created_by=org["sales_a"],
    )
    client = login(org["sales_a"])
    client.post(reverse("integrations:email_quotation", args=[lead.pk]), {"quotation_id": quotation.pk})
    assert not OutboundTask.objects.filter(provider="email").exists()


@pytest.mark.django_db
def test_email_quotation_refuses_without_a_customer_email(login, org, travel_pipeline):
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    client = login(org["sales_a"])
    client.post(reverse("integrations:email_quotation", args=[lead.pk]))
    assert not OutboundTask.objects.filter(provider="email").exists()
