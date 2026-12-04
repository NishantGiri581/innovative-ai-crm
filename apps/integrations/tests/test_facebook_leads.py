"""Facebook/Instagram Lead Ads: field mapping, signature verification, the webhook, and filing a
lead through the same intake path as the website form. Every Graph API call is mocked."""

from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.integrations import adapters, services
from apps.integrations.models import InboundEvent, IntegrationSettings
from apps.integrations.providers import facebook_leads
from apps.leads.models import Lead


@pytest.fixture
def configured(settings):
    settings.META_APP_SECRET = "test-meta-secret"  # noqa: S105
    settings.META_VERIFY_TOKEN = "test-meta-verify"  # noqa: S105
    settings.META_PAGE_ACCESS_TOKEN = "test-page-token"  # noqa: S105


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _enable(branch):
    row = IntegrationSettings.current()
    row.facebook_leads_enabled = True
    row.website_intake_branch = branch
    row.save()
    return row


RAW_LEAD = {
    "field_data": [
        {"name": "full_name", "values": ["Vikram Rao"]},
        {"name": "phone_number", "values": ["+919988776655"]},
        {"name": "email", "values": ["vikram@example.com"]},
        {"name": "preferred_destination", "values": ["Goa"]},
    ],
    "ad_id": "ad1",
    "form_id": "form1",
}


# ------------------------------------------------------------------ field mapping


def test_parse_lead_fields_maps_known_fields_and_keeps_custom_questions():
    data = facebook_leads.parse_lead_fields(RAW_LEAD)
    assert data["name"] == "Vikram Rao"
    assert data["phone"] == "+919988776655"
    assert data["email"] == "vikram@example.com"
    assert "preferred_destination: Goa" in data["message"]


def test_parse_lead_fields_falls_back_to_first_last_name():
    raw = {"field_data": [{"name": "first_name", "values": ["Vikram"]}, {"name": "last_name", "values": ["Rao"]}]}
    assert facebook_leads.parse_lead_fields(raw)["name"] == "Vikram Rao"


def test_fetch_lead_raises_not_configured_without_a_page_token():
    with pytest.raises(adapters.NotConfigured):
        facebook_leads.fetch_lead("leadgen-1")


def test_parse_webhook_payload_ignores_non_leadgen_changes():
    payload = {
        "entry": [
            {
                "changes": [
                    {"field": "feed", "value": {}},
                    {"field": "leadgen", "value": {"leadgen_id": "lg1", "form_id": "f1"}},
                ]
            }
        ]
    }
    events = facebook_leads.parse_webhook_payload(payload)
    assert len(events) == 1
    assert events[0] == {
        "event_id": "leadgen:lg1",
        "leadgen_id": "lg1",
        "form_id": "f1",
        "page_id": None,
        "ad_id": None,
    }


def test_verify_signature_accepts_correct_and_rejects_tampered(configured, settings):
    body = b'{"a": 1}'
    assert facebook_leads.verify_signature(body, _sign(settings.META_APP_SECRET, body)) is True
    assert facebook_leads.verify_signature(b'{"a": 2}', _sign(settings.META_APP_SECRET, body)) is False


# ------------------------------------------------------------------ intake


@pytest.mark.django_db
def test_intake_facebook_lead_creates_a_social_sourced_lead(org, travel_pipeline, configured):
    _enable(org["branch_a"])
    with patch("apps.integrations.providers.facebook_leads.fetch_lead", return_value=RAW_LEAD):
        lead = services.intake_facebook_lead("leadgen-1")
    assert lead.source == Lead.Source.SOCIAL
    assert lead.customer.phone == "+919988776655"
    assert lead.customer.email == "vikram@example.com"
    assert lead.pipeline.preset == "travel"
    assert lead.travel.destination  # the custom question's answer became the enquiry's requirement


@pytest.mark.django_db
def test_intake_facebook_lead_refuses_when_turned_off(org, travel_pipeline, configured):
    with patch("apps.integrations.providers.facebook_leads.fetch_lead", return_value=RAW_LEAD):
        with pytest.raises(services.WebsiteIntakeError, match="turned off"):
            services.intake_facebook_lead("leadgen-1")


@pytest.mark.django_db
def test_intake_facebook_lead_refuses_a_lead_with_no_phone_number(org, travel_pipeline, configured):
    _enable(org["branch_a"])
    raw = {"field_data": [{"name": "full_name", "values": ["No Phone Person"]}]}
    with patch("apps.integrations.providers.facebook_leads.fetch_lead", return_value=raw):
        with pytest.raises(services.WebsiteIntakeError):
            services.intake_facebook_lead("leadgen-2")


# ------------------------------------------------------------------ webhook (HTTP)


@pytest.mark.django_db
def test_webhook_verification_challenge(client, configured, settings):
    ok = client.get(
        reverse("facebook_leads_webhook:webhook"),
        {"hub.mode": "subscribe", "hub.verify_token": settings.META_VERIFY_TOKEN, "hub.challenge": "xyz"},
    )
    assert ok.status_code == 200 and ok.content == b"xyz"
    bad = client.get(
        reverse("facebook_leads_webhook:webhook"),
        {"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "xyz"},
    )
    assert bad.status_code == 403


def _post_event(client, settings, payload):
    body = json.dumps(payload).encode()
    return client.post(
        reverse("facebook_leads_webhook:webhook"),
        data=body,
        content_type="application/json",
        HTTP_X_HUB_SIGNATURE_256=_sign(settings.META_APP_SECRET, body),
    )


@pytest.mark.django_db
def test_webhook_rejects_an_unsigned_request(client, configured):
    response = client.post(reverse("facebook_leads_webhook:webhook"), data=b"{}", content_type="application/json")
    assert response.status_code == 403


@pytest.mark.django_db
def test_webhook_files_a_lead_exactly_once_even_if_meta_retries(client, configured, settings, org, travel_pipeline):
    _enable(org["branch_a"])
    payload = {"entry": [{"changes": [{"field": "leadgen", "value": {"leadgen_id": 123456789}}]}]}
    with patch("apps.integrations.providers.facebook_leads.fetch_lead", return_value=RAW_LEAD) as fetch:
        r1 = _post_event(client, settings, payload)
        r2 = _post_event(client, settings, payload)
        assert not fetch.called
        assert InboundEvent.objects.get().status == InboundEvent.Status.RECEIVED
        call_command("process_outbox")
        fetch.assert_called_once_with("123456789")
    assert r1.status_code == r2.status_code == 200
    assert InboundEvent.objects.filter(provider="facebook_leads").count() == 1
    assert Lead.objects.filter(source=Lead.Source.SOCIAL).count() == 1
    assert InboundEvent.objects.get().attribution == {"ad_id": "ad1", "form_id": "form1"}


@pytest.mark.django_db
def test_webhook_marks_an_unprocessable_lead_failed_without_breaking_the_response(
    client, configured, settings, org, travel_pipeline
):
    _enable(org["branch_a"])
    payload = {"entry": [{"changes": [{"field": "leadgen", "value": {"leadgen_id": "lg-bad"}}]}]}
    with patch("apps.integrations.providers.facebook_leads.fetch_lead", side_effect=RuntimeError("Graph API down")):
        response = _post_event(client, settings, payload)
        call_command("process_outbox")
    assert response.status_code == 200
    event = InboundEvent.objects.get(external_event_id="leadgen:lg-bad")
    assert event.status == InboundEvent.Status.FAILED
    client.force_login(org["owner"])
    with patch("apps.integrations.providers.facebook_leads.fetch_lead", return_value=RAW_LEAD) as fetch:
        assert client.post(reverse("integrations:inbound_lead_retry", args=[event.pk])).status_code == 302
        assert not fetch.called
        call_command("process_outbox")
    event.refresh_from_db()
    assert event.status == InboundEvent.Status.PROCESSED
