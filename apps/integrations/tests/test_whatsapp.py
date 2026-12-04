"""WhatsApp Business (Meta Cloud API): the outbound adapter, the inbound webhook, and
``process_outbox``'s "not configured" path, with every network call mocked — no test here ever
makes a real HTTP request."""

from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.integrations import adapters, services
from apps.integrations.models import InboundEvent, IntegrationSettings, OutboundTask
from apps.integrations.providers import whatsapp
from apps.leads.models import Activity
from conftest import make_customer, make_lead


@pytest.fixture
def configured(settings):
    settings.WHATSAPP_ACCESS_TOKEN = "test-token"  # noqa: S105 - test fixture value, not a real secret
    settings.WHATSAPP_PHONE_NUMBER_ID = "1234567890"
    settings.WHATSAPP_APP_SECRET = "test-app-secret"  # noqa: S105
    settings.WHATSAPP_VERIFY_TOKEN = "test-verify-token"  # noqa: S105


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# ------------------------------------------------------------------ outbound adapter


@pytest.mark.django_db
def test_send_raises_not_configured_without_credentials():
    task = services.enqueue_outbound("whatsapp", "k", {"to": "919988776655", "text": "hi"}, idempotency_key="a")
    with pytest.raises(adapters.NotConfigured):
        whatsapp.send(task)


@pytest.mark.django_db
def test_send_text_message_posts_the_expected_payload(configured):
    task = services.enqueue_outbound(
        "whatsapp", "k", {"to": "919988776655", "text": "Hello from the CRM"}, idempotency_key="b"
    )
    with patch("apps.integrations.providers.whatsapp._post") as post:
        post.return_value = {"messages": [{"id": "wamid.123"}]}
        reference = whatsapp.send(task)
    assert reference == "wamid.123"
    path, body = post.call_args[0]
    assert path == "1234567890/messages"
    assert body == {
        "messaging_product": "whatsapp",
        "to": "919988776655",
        "type": "text",
        "text": {"body": "Hello from the CRM"},
    }


@pytest.mark.django_db
def test_send_template_message_posts_the_expected_payload(configured):
    task = services.enqueue_outbound(
        "whatsapp",
        "send_quotation",
        {
            "to": "919988776655",
            "template": {
                "name": "quotation_ready",
                "language": "en",
                "components": [{"type": "body", "parameters": [{"type": "text", "text": "Goa"}]}],
            },
        },
        idempotency_key="c",
    )
    with patch("apps.integrations.providers.whatsapp._post") as post:
        post.return_value = {"messages": [{"id": "wamid.456"}]}
        whatsapp.send(task)
    _path, body = post.call_args[0]
    assert body["type"] == "template"
    assert body["template"]["name"] == "quotation_ready"
    assert body["template"]["components"][0]["parameters"][0]["text"] == "Goa"


@pytest.mark.django_db
def test_send_raises_on_an_empty_recipient(configured):
    task = services.enqueue_outbound("whatsapp", "k", {"text": "hi"}, idempotency_key="d")
    with pytest.raises(ValueError, match="to"):
        whatsapp.send(task)


@pytest.mark.django_db
def test_process_outbox_marks_whatsapp_needs_attention_without_credentials():
    """The whatsapp provider IS registered (apps.integrations.adapters.ADAPTERS); without
    credentials it must still land as needs_attention, not retry forever."""
    task = services.enqueue_outbound("whatsapp", "k", {"to": "919988776655", "text": "hi"}, idempotency_key="e")
    call_command("process_outbox")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION
    assert "not configured" in task.last_error.lower()
    assert task.attempts == 0  # not counted as a failed delivery attempt


@pytest.mark.django_db
def test_process_outbox_sends_whatsapp_when_configured(configured):
    task = services.enqueue_outbound("whatsapp", "k", {"to": "919988776655", "text": "hi"}, idempotency_key="f")
    with patch("apps.integrations.providers.whatsapp._post") as post:
        post.return_value = {"messages": [{"id": "wamid.789"}]}
        call_command("process_outbox")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.SENT
    assert task.provider_reference == "wamid.789"


# ------------------------------------------------------------------ signature + payload parsing


def test_verify_signature_accepts_a_correctly_signed_body(configured, settings):
    body = b'{"a": 1}'
    header = _sign(settings.WHATSAPP_APP_SECRET, body)
    assert whatsapp.verify_signature(body, header) is True


def test_verify_signature_rejects_a_tampered_body(configured, settings):
    header = _sign(settings.WHATSAPP_APP_SECRET, b'{"a": 1}')
    assert whatsapp.verify_signature(b'{"a": 2}', header) is False


def test_verify_signature_rejects_when_not_configured():
    assert whatsapp.verify_signature(b"{}", "sha256=whatever") is False


def test_parse_webhook_payload_flattens_messages_and_statuses():
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {"id": "wamid.1", "from": "919988776655", "type": "text", "text": {"body": "Hi"}}
                            ],
                            "statuses": [{"id": "wamid.0", "status": "delivered", "recipient_id": "919988776655"}],
                        }
                    }
                ]
            }
        ]
    }
    events = whatsapp.parse_webhook_payload(payload)
    kinds = {e["kind"] for e in events}
    assert kinds == {"message", "status"}
    message = next(e for e in events if e["kind"] == "message")
    assert message["text"] == "Hi" and message["from"] == "919988776655"
    assert message["event_id"] == "message:wamid.1"


# ------------------------------------------------------------------ inbound webhook (HTTP)


@pytest.mark.django_db
def test_webhook_verification_challenge_succeeds_with_the_right_token(client, configured, settings):
    response = client.get(
        reverse("whatsapp_webhook:webhook"),
        {"hub.mode": "subscribe", "hub.verify_token": settings.WHATSAPP_VERIFY_TOKEN, "hub.challenge": "echo-me"},
    )
    assert response.status_code == 200
    assert response.content == b"echo-me"


@pytest.mark.django_db
def test_webhook_verification_challenge_rejects_the_wrong_token(client, configured):
    response = client.get(
        reverse("whatsapp_webhook:webhook"),
        {"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "echo-me"},
    )
    assert response.status_code == 403


def _post_event(client, settings, payload):
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            change["value"].setdefault("metadata", {"phone_number_id": settings.WHATSAPP_PHONE_NUMBER_ID})
    body = json.dumps(payload).encode()
    return client.post(
        reverse("whatsapp_webhook:webhook"),
        data=body,
        content_type="application/json",
        HTTP_X_HUB_SIGNATURE_256=_sign(settings.WHATSAPP_APP_SECRET, body),
    )


@pytest.mark.django_db
def test_webhook_rejects_an_unsigned_or_wrongly_signed_request(client, configured):
    response = client.post(reverse("whatsapp_webhook:webhook"), data=b"{}", content_type="application/json")
    assert response.status_code == 403
    assert not InboundEvent.objects.exists()


@pytest.mark.django_db
def test_webhook_records_an_event_exactly_once_even_if_meta_retries(client, configured, settings):
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.s1", "status": "delivered"}]}}]}]}
    r1 = _post_event(client, settings, payload)
    r2 = _post_event(client, settings, payload)
    assert r1.status_code == r2.status_code == 200
    assert InboundEvent.objects.filter(provider="whatsapp").count() == 1


@pytest.mark.django_db
def test_webhook_logs_an_incoming_message_on_the_customers_open_lead(
    client, configured, settings, org, travel_pipeline
):
    IntegrationSettings.objects.update_or_create(pk=1, defaults={"website_intake_branch": org["branch_a"]})
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)

    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.in1",
                                    "from": "919988776655",
                                    "type": "text",
                                    "text": {"body": "Is Goa package still available?"},
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }
    response = _post_event(client, settings, payload)
    assert response.status_code == 200
    activity = Activity.objects.get(lead=lead, kind=Activity.Kind.CONTACT)
    assert activity.body == "Is Goa package still available?"
    assert lead.followups.get().channel == "whatsapp"
    event = InboundEvent.objects.get(external_event_id="message:wamid.in1")
    assert event.status == InboundEvent.Status.PROCESSED


@pytest.mark.django_db
def test_webhook_creates_customer_and_lead_for_an_unknown_number(client, configured, settings, org, travel_pipeline):
    IntegrationSettings.objects.update_or_create(pk=1, defaults={"website_intake_branch": org["branch_a"]})
    payload = {
        "entry": [
            {
                "changes": [
                    {"value": {"messages": [{"id": "wamid.in2", "from": "919999999999", "text": {"body": "hi"}}]}}
                ]
            }
        ]
    }
    response = _post_event(client, settings, payload)
    assert response.status_code == 200
    assert _post_event(client, settings, payload).status_code == 200
    event = InboundEvent.objects.get(external_event_id="message:wamid.in2")
    assert event.status == InboundEvent.Status.PROCESSED
    assert event.lead.customer.phone == "+919999999999"
    assert event.lead.followups.count() == 1
    assert Activity.objects.filter(lead=event.lead, kind=Activity.Kind.CONTACT).count() == 1


@pytest.mark.django_db
def test_webhook_does_not_process_messages_for_another_business_number(client, configured, settings):
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"phone_number_id": "different-number"},
                            "messages": [{"id": "wamid.in3", "from": "919999999999", "text": {"body": "hi"}}],
                        }
                    }
                ]
            }
        ]
    }
    assert _post_event(client, settings, payload).status_code == 200
    assert not InboundEvent.objects.exists()
