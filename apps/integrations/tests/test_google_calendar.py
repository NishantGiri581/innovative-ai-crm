"""Google Calendar sync: the adapter (create/update/delete), idempotency against the last synced
event, and the follow-up auto-sync signal. Every HTTP call is mocked."""

from __future__ import annotations

import datetime as dt
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.followups.models import FollowUp
from apps.integrations import adapters, services
from apps.integrations.models import IntegrationSettings, OutboundTask
from apps.integrations.providers import google_calendar
from conftest import make_customer, make_lead


@pytest.fixture
def configured(settings):
    settings.GOOGLE_CLIENT_ID = "client-id"
    settings.GOOGLE_CLIENT_SECRET = "client-secret"  # noqa: S105
    settings.GOOGLE_REFRESH_TOKEN = "refresh-token"  # noqa: S105


def _enable_calendar():
    row = IntegrationSettings.current()
    row.google_calendar_enabled = True
    row.save()


@pytest.fixture
def mock_google():
    with (
        patch("apps.integrations.providers.google_calendar._get_access_token", return_value="access-token"),
        patch("apps.integrations.providers.google_calendar._request") as request,
    ):
        yield request


# ------------------------------------------------------------------ adapter


@pytest.mark.django_db
def test_send_raises_not_configured_without_credentials():
    task = services.enqueue_outbound(
        "google_calendar",
        "k",
        {"summary": "s", "start": "2026-01-01T10:00:00", "end": "2026-01-01T10:30:00"},
        idempotency_key="a",
    )
    with pytest.raises(adapters.NotConfigured):
        google_calendar.send(task)


@pytest.mark.django_db
def test_send_creates_a_new_event_when_there_is_no_existing_one(configured, mock_google):
    mock_google.return_value = {"id": "evt-1"}
    task = services.enqueue_outbound(
        "google_calendar",
        "k",
        {"summary": "Follow up", "description": "d", "start": "2026-01-01T10:00:00", "end": "2026-01-01T10:30:00"},
        idempotency_key="b",
    )
    reference = google_calendar.send(task)
    assert reference == "evt-1"
    method, path = mock_google.call_args[0][:2]
    assert method == "POST"
    assert path == "calendars/primary/events"


@pytest.mark.django_db
def test_send_patches_the_existing_event_instead_of_creating_a_new_one(configured, mock_google):
    mock_google.return_value = {"id": "evt-1"}
    task = services.enqueue_outbound(
        "google_calendar",
        "k",
        {
            "summary": "Follow up (rescheduled)",
            "start": "2026-01-02T10:00:00",
            "end": "2026-01-02T10:30:00",
            "existing_event_id": "evt-1",
        },
        idempotency_key="c",
    )
    google_calendar.send(task)
    method, path = mock_google.call_args[0][:2]
    assert method == "PATCH"
    assert path == "calendars/primary/events/evt-1"


@pytest.mark.django_db
def test_send_deletes_the_existing_event(configured, mock_google):
    task = services.enqueue_outbound(
        "google_calendar", "k", {"delete": True, "existing_event_id": "evt-1"}, idempotency_key="d"
    )
    google_calendar.send(task)
    method, path = mock_google.call_args[0][:2]
    assert method == "DELETE"
    assert path == "calendars/primary/events/evt-1"


@pytest.mark.django_db
def test_send_delete_is_a_noop_if_nothing_was_ever_synced(configured, mock_google):
    task = services.enqueue_outbound("google_calendar", "k", {"delete": True}, idempotency_key="e")
    reference = google_calendar.send(task)
    assert reference == ""
    mock_google.assert_not_called()


# ------------------------------------------------------------------ enqueue helpers: idempotency + event reuse


@pytest.mark.django_db
def test_enqueue_calendar_sync_reuses_the_last_sent_events_id(org, travel_pipeline, configured, mock_google):
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    start = timezone.now() + dt.timedelta(days=1)

    task1 = services.enqueue_calendar_sync(lead, summary="s1", start=start, end=start + dt.timedelta(minutes=30))
    mock_google.return_value = {"id": "evt-99"}
    google_calendar.send(task1)
    task1.mark_sent("evt-99")

    lead.requirement = "Updated requirement"
    lead.save()  # bumps updated_at, which the idempotency key is built from
    task2 = services.enqueue_calendar_sync(lead, summary="s2", start=start, end=start + dt.timedelta(minutes=30))
    assert task2.payload["existing_event_id"] == "evt-99"
    assert task2.pk != task1.pk


@pytest.mark.django_db
def test_enqueue_calendar_sync_is_idempotent_for_the_same_unchanged_object(org, travel_pipeline):
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    start = timezone.now() + dt.timedelta(days=1)
    t1 = services.enqueue_calendar_sync(lead, summary="s", start=start, end=start)
    t2 = services.enqueue_calendar_sync(lead, summary="s", start=start, end=start)
    assert t1.pk == t2.pk


# ------------------------------------------------------------------ process_outbox integration


@pytest.mark.django_db
def test_process_outbox_syncs_when_configured(configured, mock_google):
    mock_google.return_value = {"id": "evt-1"}
    services.enqueue_outbound(
        "google_calendar",
        "k",
        {"summary": "s", "start": "2026-01-01T10:00:00", "end": "2026-01-01T10:30:00"},
        idempotency_key="f",
    )
    call_command("process_outbox")
    task = OutboundTask.objects.get(idempotency_key="f")
    assert task.status == OutboundTask.Status.SENT
    assert task.provider_reference == "evt-1"


# ------------------------------------------------------------------ follow-up auto-sync signal


@pytest.mark.django_db
def test_scheduling_a_followup_queues_a_calendar_sync_when_enabled(org, travel_pipeline):
    _enable_calendar()
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    followup = FollowUp.objects.create(
        lead=lead,
        branch=org["branch_a"],
        assigned_to=org["sales_a"],
        due_at=timezone.now() + dt.timedelta(days=1),
        purpose="Call back",
        created_by=org["sales_a"],
    )
    task = OutboundTask.objects.get(provider="google_calendar", object_id=followup.pk)
    assert "Priya Sharma" in task.payload["summary"]


@pytest.mark.django_db
def test_followups_do_not_sync_to_calendar_when_the_integration_is_off(org, travel_pipeline):
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    FollowUp.objects.create(
        lead=lead,
        branch=org["branch_a"],
        assigned_to=org["sales_a"],
        due_at=timezone.now() + dt.timedelta(days=1),
        purpose="Call back",
        created_by=org["sales_a"],
    )
    assert not OutboundTask.objects.filter(provider="google_calendar").exists()


@pytest.mark.django_db
def test_completing_a_followup_queues_the_calendar_event_for_deletion(org, travel_pipeline):
    _enable_calendar()
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    followup = FollowUp.objects.create(
        lead=lead,
        branch=org["branch_a"],
        assigned_to=org["sales_a"],
        due_at=timezone.now() + dt.timedelta(days=1),
        purpose="Call back",
        created_by=org["sales_a"],
    )
    sync_task = OutboundTask.objects.get(provider="google_calendar", object_id=followup.pk)
    sync_task.mark_sent("evt-123")

    followup.status = "done"
    followup.completed_at = timezone.now()
    followup.completed_by = org["sales_a"]
    followup.outcome = "connected"
    followup.save()

    delete_task = (
        OutboundTask.objects.filter(provider="google_calendar", object_id=followup.pk).order_by("-created_at").first()
    )
    assert delete_task.payload == {"delete": True, "existing_event_id": "evt-123"}
