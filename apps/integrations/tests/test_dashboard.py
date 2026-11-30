"""The owner-only Integrations screen: permissions, viewing queue health, and saving settings."""

from __future__ import annotations

import pytest
from django.urls import reverse

from apps.integrations import services
from apps.integrations.models import IntegrationSettings, OutboundTask


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["manager_a", "sales_a"])
def test_dashboard_is_owner_only(login, org, who):
    client = login(org[who])
    response = client.get(reverse("integrations:dashboard"))
    assert response.status_code == 403


@pytest.mark.django_db
def test_owner_can_view_the_dashboard(login, org):
    client = login(org["owner"])
    services.enqueue_outbound("whatsapp", "send_quotation", {}, idempotency_key="k1")
    response = client.get(reverse("integrations:dashboard"))
    assert response.status_code == 200
    assert b"Integrations" in response.content


@pytest.mark.django_db
def test_owner_can_turn_on_the_website_form_and_pick_a_branch(login, org):
    client = login(org["owner"])
    response = client.post(
        reverse("integrations:settings_update"),
        {"website_enabled": "on", "website_intake_branch": org["branch_a"].pk},
    )
    assert response.status_code == 302
    settings_row = IntegrationSettings.current()
    assert settings_row.website_enabled is True
    assert settings_row.website_intake_branch_id == org["branch_a"].pk


@pytest.mark.django_db
def test_sales_cannot_change_integration_settings(login, org):
    client = login(org["sales_a"])
    response = client.post(
        reverse("integrations:settings_update"),
        {"website_enabled": "on", "website_intake_branch": org["branch_a"].pk},
    )
    assert response.status_code == 403
    assert IntegrationSettings.current().website_enabled is False


@pytest.mark.django_db
def test_owner_can_retry_a_failed_task(login, org):
    task = services.enqueue_outbound("email", "k", {}, idempotency_key="retry-me")
    task.max_attempts = 1
    task.save(update_fields=["max_attempts"])
    task.mark_failed("boom")
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION

    client = login(org["owner"])
    response = client.post(reverse("integrations:outbox_retry", args=[task.pk]))
    assert response.status_code == 302
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.QUEUED
    assert task.attempts == 0


@pytest.mark.django_db
def test_razorpay_task_retry_requires_provider_check(login, org):
    task = services.enqueue_outbound(
        "razorpay",
        "create_payment_link",
        {"amount": "5000.00"},
        idempotency_key="razorpay-retry-check",
    )
    task.status = OutboundTask.Status.NEEDS_ATTENTION
    task.save(update_fields=["status"])
    client = login(org["owner"])

    response = client.post(reverse("integrations:outbox_retry", args=[task.pk]))
    task.refresh_from_db()
    assert response.status_code == 302
    assert task.status == OutboundTask.Status.NEEDS_ATTENTION

    response = client.post(
        reverse("integrations:outbox_retry", args=[task.pk]),
        {"confirm_provider_checked": "yes"},
    )
    task.refresh_from_db()
    assert response.status_code == 302
    assert task.status == OutboundTask.Status.QUEUED
