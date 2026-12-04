"""The durable outbox/inbox: idempotent enqueue, claiming due work, backoff, and
``process_outbox`` provider outcome handling."""

from __future__ import annotations

import datetime as dt

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.integrations import services
from apps.integrations.models import InboundEvent, OutboundTask


@pytest.mark.django_db
def test_enqueue_outbound_is_idempotent():
    task1 = services.enqueue_outbound("whatsapp", "send_quotation", {"a": 1}, idempotency_key="lead:1:quote")
    task2 = services.enqueue_outbound("whatsapp", "send_quotation", {"a": 2}, idempotency_key="lead:1:quote")
    assert task1.pk == task2.pk
    assert OutboundTask.objects.count() == 1
    assert task2.payload == {"a": 1}  # the second call did not overwrite the first


@pytest.mark.django_db
def test_enqueue_outbound_links_the_related_object(org):
    task = services.enqueue_outbound(
        "email", "send_quotation", {}, idempotency_key="lead:9:quote", related=org["owner"]
    )
    assert task.related_object == org["owner"]


@pytest.mark.django_db
def test_claim_due_tasks_only_returns_queued_tasks_whose_time_has_come():
    due = services.enqueue_outbound("email", "k", {}, idempotency_key="due")
    not_yet = services.enqueue_outbound("email", "k", {}, idempotency_key="not-yet")
    not_yet.next_attempt_at = timezone.now() + dt.timedelta(hours=1)
    not_yet.save(update_fields=["next_attempt_at"])
    sent = services.enqueue_outbound("email", "k", {}, idempotency_key="already-sent")
    sent.mark_sent("msg-1")

    claimed = {t.pk for t in services.claim_due_tasks()}
    assert claimed == {due.pk}


@pytest.mark.django_db
def test_mark_failed_backs_off_then_needs_attention_at_max_attempts():
    task = services.enqueue_outbound("email", "k", {}, idempotency_key="flaky")
    task.max_attempts = 2
    task.save(update_fields=["max_attempts"])

    task.mark_failed("timeout")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.QUEUED
    assert task.attempts == 1
    assert task.next_attempt_at > timezone.now()

    task.mark_failed("timeout again")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION
    assert task.attempts == 2
    assert "timeout again" in task.last_error


@pytest.mark.django_db
def test_mark_sent_records_the_provider_reference():
    task = services.enqueue_outbound("email", "k", {}, idempotency_key="ok")
    task.mark_sent("provider-msg-123")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.SENT
    assert task.provider_reference == "provider-msg-123"


@pytest.mark.django_db
def test_record_inbound_is_idempotent_per_provider_and_event_id():
    event1, is_new1 = services.record_inbound("razorpay", "evt_1", {"status": "captured"})
    event2, is_new2 = services.record_inbound("razorpay", "evt_1", {"status": "captured"})
    assert is_new1 is True
    assert is_new2 is False
    assert event1.pk == event2.pk
    assert InboundEvent.objects.count() == 1


@pytest.mark.django_db
def test_record_inbound_does_not_collide_across_providers():
    services.record_inbound("razorpay", "evt_1", {})
    _event, is_new = services.record_inbound("whatsapp", "evt_1", {})
    assert is_new is True
    assert InboundEvent.objects.count() == 2


@pytest.mark.django_db
def test_process_outbox_marks_unconfigured_providers_needs_attention(capsys):
    # A provider name with no adapter registered at all (every real provider gets one sooner or
    # later — see test_whatsapp.py / test_email.py for the "adapter exists but not configured" path).
    task = services.enqueue_outbound("no_adapter_yet", "send_quotation", {}, idempotency_key="no-adapter-yet")
    call_command("process_outbox")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION
    assert "No adapter configured" in task.last_error
    assert "needs attention" in capsys.readouterr().out


@pytest.mark.django_db
def test_process_outbox_uses_a_registered_adapter(monkeypatch):
    from apps.integrations import adapters

    def fake_send(task):
        return "fake-ref-1"

    monkeypatch.setitem(adapters.ADAPTERS, "email", fake_send)
    task = services.enqueue_outbound("email", "send_quotation", {}, idempotency_key="goes-through")
    call_command("process_outbox")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.SENT
    assert task.provider_reference == "fake-ref-1"


@pytest.mark.django_db
def test_process_outbox_retries_on_adapter_failure(monkeypatch):
    from apps.integrations import adapters

    def failing_send(task):
        raise RuntimeError("provider unreachable with private details")

    monkeypatch.setitem(adapters.ADAPTERS, "email", failing_send)
    task = services.enqueue_outbound("email", "retryable-test", {}, idempotency_key="flaky-provider")
    call_command("process_outbox")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.QUEUED
    assert task.attempts == 1
    assert "Provider request failed" in task.last_error
    assert "private details" not in task.last_error


@pytest.mark.django_db
def test_process_outbox_does_not_automatically_retry_uncertain_provider_creates(monkeypatch):
    from apps.integrations import adapters

    def uncertain_create(task):
        raise adapters.NeedsAttention("Check the provider before retrying.")

    monkeypatch.setitem(adapters.ADAPTERS, "razorpay", uncertain_create)
    task = services.enqueue_outbound("razorpay", "create_payment_link", {}, idempotency_key="uncertain-create")

    call_command("process_outbox")

    task.refresh_from_db()
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION
    assert task.attempts == 0
    assert "Check the provider" in task.last_error


@pytest.mark.django_db
def test_process_outbox_recovers_stale_syncing_tasks(monkeypatch):
    from apps.integrations import adapters

    monkeypatch.setitem(adapters.ADAPTERS, "email", lambda task: "recovered-ref")
    task = services.enqueue_outbound("email", "send", {}, idempotency_key="stale-syncing")
    task.status = OutboundTask.Status.SYNCING
    task.save(update_fields=["status"])
    OutboundTask.objects.filter(pk=task.pk).update(updated_at=timezone.now() - dt.timedelta(minutes=20))

    call_command("process_outbox")

    task.refresh_from_db()
    assert task.status == OutboundTask.Status.SENT
