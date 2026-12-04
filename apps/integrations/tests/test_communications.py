"""Phase 28 checks use synthetic senders, uploads and provider outcomes."""

import hashlib
import hmac
import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.integrations.models import IntegrationSettings, OutboundTask
from apps.leads.models import Lead

pytestmark = pytest.mark.django_db


@pytest.fixture
def comms(settings, org, travel_pipeline):
    settings.WHATSAPP_APP_SECRET = "synthetic-comms"
    settings.WHATSAPP_VERIFY_TOKEN = "synthetic-verify"
    settings.WHATSAPP_PHONE_NUMBER_ID = "987654321"
    settings.WHATSAPP_ACCESS_TOKEN = "synthetic-outbound"
    settings.CRM_MESSAGE_ATTACHMENT_KEYS = Fernet.generate_key().decode()
    row = IntegrationSettings.current()
    row.website_intake_branch = org["branch_a"]
    row.save()
    return org


def whatsapp_event(client, settings, **value):
    value["metadata"] = {"phone_number_id": settings.WHATSAPP_PHONE_NUMBER_ID}
    body = json.dumps({"entry": [{"changes": [{"value": value}]}]}).encode()
    digest = hmac.new(settings.WHATSAPP_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    response = client.post(
        reverse("whatsapp_webhook:webhook"),
        body,
        content_type="application/json",
        HTTP_X_HUB_SIGNATURE_256=f"sha256={digest}",
    )
    assert response.status_code == 200


def inbound_message(client, settings, event_id="wamid.synthetic-1", body="Is the Goa tour available?"):
    whatsapp_event(
        client,
        settings,
        messages=[
            {
                "id": event_id,
                "from": "919988776655",
                "type": "text",
                "text": {"body": body},
                "timestamp": str(int(timezone.now().timestamp())),
            }
        ],
    )
    lead = Lead.objects.get()
    return lead.pk


def inbox_detail(client, lead_id):
    return client.get(reverse("communications:detail", args=[lead_id]))


def inbox_action(client, lead_id, **kwargs):
    return client.post(reverse("communications:action", args=[lead_id]), kwargs)


def test_unknown_sender_creates_linked_conversation_and_unread_is_per_staff(client, settings, comms):
    lead_id = inbound_message(client, settings)
    lead = Lead.objects.get(pk=lead_id)
    client.force_login(lead.assigned_to)
    page = inbox_detail(client, lead_id)
    assert page.status_code == 200
    assert page.context["unread"]
    assert lead.customer.phone == "+919988776655"
    assert b"Is the Goa tour available?" in page.content
    url = reverse("communications:list")
    assert len(client.get(url, {"unread": "1"}).context["page"].object_list) == 1

    # A newer arrival must remain unread when the staff member acknowledges the earlier page.
    inbound_message(client, settings, "wamid.synthetic-2", "Could you share the dates?")
    assert inbox_action(client, lead_id, action="read", through=page.context["read_through"]).status_code == 302
    refreshed = inbox_detail(client, lead_id)
    assert refreshed.context["unread"]
    assert inbox_action(client, lead_id, action="read", through=refreshed.context["read_through"]).status_code == 302
    inbound_message(client, settings, "wamid.synthetic-2", "Provider replay")
    assert not inbox_detail(client, lead_id).context["unread"]
    assert not client.get(url, {"unread": "1"}).context["page"].object_list
    client.force_login(comms["manager_a"])
    assert inbox_detail(client, lead_id).context["unread"]


def test_inbox_assignment_is_branch_scoped_and_audited(client, settings, comms):
    lead_id = inbound_message(client, settings)
    client.force_login(comms["manager_b"])
    assert inbox_detail(client, lead_id).status_code == 404
    assert inbox_action(client, lead_id, action="assign", assignee=comms["sales_b"].pk).status_code == 404
    client.force_login(comms["manager_a"])
    assert inbox_action(client, lead_id, action="assign", assignee=comms["sales_b"].pk).status_code == 400
    assert inbox_action(client, lead_id, action="assign", assignee=comms["sales_a2"].pk).status_code == 302
    client.force_login(comms["sales_a"])
    assert inbox_detail(client, lead_id).status_code == 404
    client.force_login(comms["sales_a2"])
    assert inbox_detail(client, lead_id).status_code == 200
    assert inbox_action(client, lead_id, action="assign", assignee=comms["sales_a"].pk).status_code == 403
    assert AuditEvent.objects.filter(action="communications.assigned", actor=comms["manager_a"]).count() == 1


def test_note_attachment_is_encrypted_and_scoped_and_never_enqueued(client, settings, comms):
    from apps.integrations.models import CommunicationAttachment

    lead_id = inbound_message(client, settings)
    client.force_login(comms["sales_a"])
    upload = SimpleUploadedFile("private.pdf", b"%PDF-1.7\nsynthetic private bytes", "application/pdf")
    assert inbox_action(client, lead_id, action="note", body="Internal handover", file=upload).status_code == 302
    attachment = CommunicationAttachment.objects.get()
    assert b"synthetic private bytes" not in bytes(attachment.ciphertext)
    url = reverse("communications:attachment", args=[lead_id, attachment.pk])
    response = client.get(url)
    assert response.content == b"%PDF-1.7\nsynthetic private bytes"
    assert "attachment" in response.headers["Content-Disposition"]
    assert "no-store" in response.headers["Cache-Control"]
    assert "private.pdf" not in response.headers["Content-Disposition"]
    assert not OutboundTask.objects.exists()
    client.force_login(comms["sales_b"])
    assert client.get(url).status_code == 404


def test_bad_attachment_and_missing_key_do_not_write_note(client, settings, comms):
    lead_id = inbound_message(client, settings)
    client.force_login(comms["owner"])
    wrong_type = SimpleUploadedFile("test.pdf", b"<script>unsafe</script>", "application/pdf")
    assert inbox_action(client, lead_id, action="note", body="Rejected note", file=wrong_type).status_code == 400
    settings.CRM_MESSAGE_ATTACHMENT_KEYS = ""
    pdf = SimpleUploadedFile("test.pdf", b"%PDF-1.7\nsynthetic", "application/pdf")
    assert inbox_action(client, lead_id, action="note", body="Unavailable note", file=pdf).status_code == 503
    assert b"Rejected note" not in inbox_detail(client, lead_id).content
    assert b"Unavailable note" not in inbox_detail(client, lead_id).content


def test_suggestion_never_sends_and_approved_reply_tracks_delivery(client, settings, comms):
    lead_id = inbound_message(client, settings)
    client.force_login(comms["owner"])
    url = reverse("communications:detail", args=[lead_id])
    draft = client.get(url, {"draft": "suggest"}).context["reply_form"].initial
    assert draft["body"]
    assert not OutboundTask.objects.exists()
    fields = {"action": "reply", "body": draft["body"], "token": draft["token"], "inbound_id": draft["inbound_id"]}
    assert inbox_action(client, lead_id, **fields).status_code == 400
    assert inbox_action(client, lead_id, **fields, approve="on").status_code == 302
    assert inbox_action(client, lead_id, **fields, approve="on").status_code == 302
    assert OutboundTask.objects.count() == 1

    # Record a status callback before the worker has persisted the provider reference.
    receipt = {"id": "wamid.out", "status": "delivered", "recipient_id": "919988776655"}
    whatsapp_event(client, settings, statuses=[receipt])
    with patch("apps.integrations.providers.whatsapp.send", return_value="wamid.out") as send:
        call_command("process_outbox")
    send.assert_called_once()
    assert b"Delivered" in inbox_detail(client, lead_id).content
    whatsapp_event(client, settings, statuses=[{**receipt, "status": "sent"}])
    assert b"Delivered" in inbox_detail(client, lead_id).content
    assert AuditEvent.objects.filter(action="communications.reply_approved", actor=comms["owner"]).count() == 1


@pytest.mark.parametrize("reassign", [False, True])
def test_approved_reply_is_not_automatically_retried_or_sent_after_losing_access(client, settings, comms, reassign):
    lead_id = inbound_message(client, settings)
    client.force_login(comms["sales_a"])
    form = inbox_detail(client, lead_id).context["reply_form"].initial
    assert (
        inbox_action(
            client,
            lead_id,
            action="reply",
            approve="on",
            token=form["token"],
            inbound_id=form["inbound_id"],
            body="I’ll check and follow up.",
        ).status_code
        == 302
    )
    task = OutboundTask.objects.get()
    if reassign:
        client.force_login(comms["manager_a"])
        assert inbox_action(client, lead_id, action="assign", assignee=comms["sales_a2"].pk).status_code == 302
    with patch(
        "apps.integrations.providers.whatsapp.send", side_effect=TimeoutError("private provider response")
    ) as send:
        call_command("process_outbox")
        call_command("process_outbox")
    assert send.call_count == (0 if reassign else 1)
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION
    assert "private provider response" not in task.last_error
    assert AuditEvent.objects.filter(action="communications.delivery_needs_attention").count() == 1
    client.force_login(comms["owner"])
    client.post(reverse("integrations:outbox_retry", args=[task.pk]))
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION


def test_attachment_route_requires_csrf_and_caps_upload_before_parsing(settings, comms):
    from apps.integrations.communication_files import NOTE_REQUEST_LIMIT

    client = Client(enforce_csrf_checks=True)
    lead_id = inbound_message(client, settings)
    client.force_login(comms["owner"])
    assert inbox_action(client, lead_id, action="note", body="Missing CSRF").status_code == 403
    attachment = SimpleUploadedFile("large.pdf", b"%PDF-1.7\n" + b"x" * NOTE_REQUEST_LIMIT, "application/pdf")
    assert inbox_action(client, lead_id, action="note", body="Oversized", file=attachment).status_code == 413


def test_valid_attachment_stays_in_memory_without_a_plaintext_temp_file(client, settings, comms, tmp_path):
    settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 1
    settings.FILE_UPLOAD_TEMP_DIR = str(tmp_path)
    lead_id = inbound_message(client, settings)
    client.force_login(comms["owner"])
    contents = b"%PDF-1.7\n" + b"synthetic" * 40000
    attachment = SimpleUploadedFile("valid.pdf", contents, "application/pdf")
    with patch(
        "django.core.files.uploadhandler.TemporaryUploadedFile", side_effect=AssertionError("Unencrypted spool")
    ):
        assert inbox_action(client, lead_id, action="note", body="Document", file=attachment).status_code == 302
    assert not list(tmp_path.iterdir())


def test_late_whatsapp_webhook_cannot_open_a_fresh_reply_window(client, settings, comms):
    old = str(int((timezone.now() - timedelta(hours=25)).timestamp()))
    whatsapp_event(
        client,
        settings,
        messages=[
            {
                "id": "wamid.old",
                "from": "919988776655",
                "type": "text",
                "text": {"body": "Old question"},
                "timestamp": old,
            }
        ],
    )
    lead_id = Lead.objects.get().pk
    client.force_login(comms["owner"])
    response = inbox_detail(client, lead_id)
    assert not response.context["can_reply"]
    form = response.context["reply_form"].initial
    assert (
        inbox_action(
            client,
            lead_id,
            action="reply",
            approve="on",
            body="Late reply",
            token=form["token"],
            inbound_id=form["inbound_id"],
        ).status_code
        == 400
    )
    assert not OutboundTask.objects.exists()


def test_signed_email_intake_and_reply_use_only_the_verified_destination(client, settings, comms):
    settings.INBOUND_EMAIL_SECRET = "synthetic-mail-ingress"
    settings.EMAIL_HOST = "example.test"
    settings.EMAIL_HOST_USER = "sender@example.test"
    settings.EMAIL_HOST_PASSWORD = "synthetic-smtp"
    timestamp = str(int(timezone.now().timestamp()))
    body = json.dumps(
        {
            "event_id": "email-example",
            "name": "Test sender",
            "email": "sender@example.test",
            "message": "Could you confirm the cancellation terms?",
        }
    ).encode()
    signature = hmac.new(
        settings.INBOUND_EMAIL_SECRET.encode(),
        b"email." + timestamp.encode() + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    result = client.post(
        "/public/inbound/email/",
        body,
        content_type="application/json",
        HTTP_X_INBOUND_TIMESTAMP=timestamp,
        HTTP_X_INBOUND_SIGNATURE=f"sha256={signature}",
    )
    assert result.status_code == 200
    lead = Lead.objects.get()
    client.force_login(comms["owner"])
    page = inbox_detail(client, lead.pk)
    assert b"Could you confirm the cancellation terms?" in page.content
    form = page.context["reply_form"].initial
    result = inbox_action(
        client,
        lead.pk,
        action="reply",
        approve="on",
        token=form["token"],
        inbound_id=form["inbound_id"],
        body="I’ll check the applicable terms.",
        to="ignored@example.test",
    )
    assert result.status_code == 302
    assert OutboundTask.objects.get().payload["to"] == ["sender@example.test"]
    with patch("apps.integrations.providers.email.EmailMessage.send", return_value=1) as send:
        call_command("process_outbox")
    send.assert_called_once()
    assert b"Sent" in inbox_detail(client, lead.pk).content
