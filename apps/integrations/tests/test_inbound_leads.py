"""Phase 27. All requests and provider responses are synthetic."""

import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.integrations.models import InboundEvent, IntegrationSettings
from apps.leads.models import Lead

pytestmark = pytest.mark.django_db
RELAY_SECRET = "synthetic-inbound-test"


@pytest.fixture
def intake(settings, org, travel_pipeline):
    row = IntegrationSettings.current()
    row.website_intake_branch = org["branch_a"]
    row.website_enabled = True
    row.save()
    return row


def relay(client, settings, provider, *, data=None, signed=True, age=0):
    if settings is not None:
        setattr(settings, f"INBOUND_{provider.upper()}_SECRET", RELAY_SECRET)
    body = json.dumps(
        data
        if data is not None
        else {
            "event_id": "synthetic-1",
            "name": "Test Traveller",
            "email": "traveller@example.test",
            "destination": "Goa",
            "utm_source": "test-source",
            "utm_campaign": "summer",
            "referral": "partner",
            "campaign_id": "campaign-123",
        }
    ).encode()
    timestamp = str(int(timezone.now().timestamp()) - age)
    signed_body = provider.encode() + b"." + timestamp.encode() + b"." + body
    signature = hmac.new(RELAY_SECRET.encode(), signed_body, hashlib.sha256).hexdigest()
    return client.post(
        f"/public/inbound/{provider}/",
        data=body,
        content_type="application/json",
        HTTP_X_INBOUND_TIMESTAMP=timestamp,
        HTTP_X_INBOUND_SIGNATURE=f"sha256={signature}" if signed else "",
    )


@pytest.mark.parametrize("provider", ["website", "email", "telegram", "google", "telephony"])
def test_signed_relay_creates_audited_lead_and_followup_once(client, settings, intake, provider):
    assert relay(client, settings, provider).status_code == 200
    assert relay(client, settings, provider).status_code == 200
    event = InboundEvent.objects.get(provider=provider)
    lead = Lead.objects.get()
    customer = Customer.objects.get()
    assert event.status == InboundEvent.Status.PROCESSED
    assert event.lead == lead
    assert event.attribution == {
        "utm_source": "test-source",
        "utm_campaign": "summer",
        "referral": "partner",
        "campaign_id": "campaign-123",
    }
    assert lead.customer == customer and customer.email == "traveller@example.test"
    assert customer.phone == ""
    assert lead.branch_id == intake.website_intake_branch_id
    assert lead.assigned_to.role == "sales"
    assert FollowUp.objects.get(lead=lead).assigned_to_id == lead.assigned_to_id
    assert AuditEvent.objects.filter(action="inbound.lead_processed", actor=None).count() == 1


def test_relay_rejects_unsigned_expired_disabled_and_malformed_requests(client, settings, intake):
    assert client.post("/public/inbound/email/", {}, content_type="application/json").status_code == 403
    assert relay(client, settings, "email", signed=False).status_code == 403
    assert relay(client, settings, "email", age=301).status_code == 403
    for data in (
        [],
        {"event_id": "x", "name": "No contact"},
        {"event_id": "x", "phone": ["123"]},
        {"event_id": "x", "name": "Bad\ud800Name", "email": "traveller@example.test"},
    ):
        assert relay(client, settings, "email", data=data).status_code == 400
    assert not InboundEvent.objects.exists()
    assert not Lead.objects.exists()


def test_routing_does_not_attach_to_a_customer_from_another_branch(client, settings, intake, org):
    Customer.objects.create(
        name="Other branch",
        email="traveller@example.test",
        phone="+919888777666",
        branch=org["branch_b"],
        assigned_to=org["sales_b"],
        created_by=org["sales_b"],
    )
    assert relay(client, settings, "email").status_code == 200
    assert Customer.objects.count() == 2
    assert Lead.objects.get().customer.branch_id == intake.website_intake_branch_id


def test_failed_processing_is_atomic_durable_and_owner_can_retry(client, settings, intake, org):
    with patch("apps.leads.services.create_lead", side_effect=RuntimeError("private provider data")):
        assert relay(client, settings, "email").status_code == 200
    event = InboundEvent.objects.get()
    assert event.status == InboundEvent.Status.FAILED and "private provider data" not in event.error
    assert not Customer.objects.exists()
    assert not FollowUp.objects.exists()
    assert not AuditEvent.objects.filter(action="customer.created").exists()
    retry = reverse("integrations:inbound_lead_retry", args=[event.pk])
    client.force_login(org["manager_a"])
    assert client.post(retry).status_code == 403
    client.force_login(org["owner"])
    assert client.post(retry).status_code == 302
    assert client.post(retry).status_code == 302
    assert Customer.objects.count() == Lead.objects.count() == FollowUp.objects.count() == 1


def test_worker_recovers_an_event_left_received_after_webhook_interrupt(client, settings, intake):
    with patch("apps.integrations.inbound.process_event"):
        assert relay(client, settings, "email").status_code == 200
    assert InboundEvent.objects.get().status == InboundEvent.Status.RECEIVED
    call_command("process_outbox")
    assert InboundEvent.objects.get().status == InboundEvent.Status.PROCESSED
    assert Lead.objects.count() == 1


def test_pending_event_retains_its_branch_and_only_authorized_staff_see_attribution(client, settings, intake, org):
    with patch("apps.integrations.inbound.process_event"):
        assert relay(client, settings, "email").status_code == 200
    intake.website_intake_branch = org["branch_b"]
    intake.save()
    call_command("process_outbox")
    lead = Lead.objects.get()
    assert lead.branch == org["branch_a"]
    url = reverse("leads:detail", args=[lead.pk])
    client.force_login(org["manager_b"])
    assert client.get(url).status_code == 404
    client.force_login(org["manager_a"])
    assert b"campaign-123" in client.get(url).content


def test_conflicting_phone_and_email_records_are_held_for_review(client, settings, intake, org):
    for phone, email in (("+919988777666", "one@example.test"), ("+919988777667", "two@example.test")):
        Customer.objects.create(
            name="Synthetic traveller",
            phone=phone,
            email=email,
            branch=org["branch_a"],
            assigned_to=org["sales_a"],
            created_by=org["sales_a"],
        )
    assert (
        relay(
            client,
            settings,
            "google",
            data={
                "event_id": "conflict-1",
                "name": "Synthetic lead",
                "phone": "+919988777666",
                "email": "two@example.test",
            },
        ).status_code
        == 200
    )
    assert InboundEvent.objects.get().status == InboundEvent.Status.FAILED
    assert not Lead.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_events_create_one_customer_and_process_each_distinct_enquiry(settings, intake):
    start = Barrier(3)
    settings.INBOUND_EMAIL_SECRET = RELAY_SECRET

    def deliver(event_id):
        try:
            start.wait(timeout=10)
            return relay(
                Client(),
                None,
                "email",
                data={"event_id": event_id, "name": "Test Traveller", "email": "traveller@example.test"},
            ).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=3) as workers:
        assert list(workers.map(deliver, ["message-1", "message-1", "message-2"])) == [200, 200, 200]
    assert InboundEvent.objects.count() == Lead.objects.count() == FollowUp.objects.count() == 2
    assert Customer.objects.count() == 1
