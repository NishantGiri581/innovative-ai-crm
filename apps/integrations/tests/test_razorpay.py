"""Razorpay payment links: the adapter, webhook signature/event parsing, and recording a verified
payment against the right deal. Every HTTP call is mocked — no test here ever reaches Razorpay."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import json
import urllib.error
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import transaction
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.integrations import adapters, services
from apps.integrations.models import InboundEvent, OutboundTask
from apps.integrations.providers import razorpay
from apps.sales import services as sales_services
from apps.sales.models import Deal, Payment
from apps.sales.selectors import deals_for
from conftest import make_customer, make_lead


@pytest.fixture
def configured(settings):
    settings.RAZORPAY_ENABLED = True
    settings.RAZORPAY_KEY_ID = "rzp_test_key"
    settings.RAZORPAY_KEY_SECRET = "test-key-secret"  # noqa: S105
    settings.RAZORPAY_WEBHOOK_SECRET = "test-webhook-secret"  # noqa: S105


def _sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def make_deal(org, travel_pipeline, *, amount=Decimal("50000.00")):
    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    return Deal.objects.create(
        lead=lead,
        customer=customer,
        branch=org["branch_a"],
        assigned_to=org["sales_a"],
        amount=amount,
        won_on=timezone.localdate(),
        closed_by=org["sales_a"],
    )


# ------------------------------------------------------------------ outbound adapter


@pytest.mark.django_db
def test_create_payment_link_raises_not_configured_without_credentials():
    task = services.enqueue_outbound("razorpay", "create_payment_link", {"amount": "5000.00"}, idempotency_key="a")
    with pytest.raises(adapters.NotConfigured):
        razorpay.create_payment_link(task)


@pytest.mark.parametrize("missing", ["RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"])
def test_razorpay_stays_disabled_when_any_required_credential_is_missing(settings, missing):
    settings.RAZORPAY_ENABLED = True
    settings.RAZORPAY_KEY_ID = "test-key-id"
    settings.RAZORPAY_KEY_SECRET = "test-key-secret"  # noqa: S105
    settings.RAZORPAY_WEBHOOK_SECRET = "test-webhook-secret"  # noqa: S105
    setattr(settings, missing, "")
    assert razorpay.is_configured() is False


@pytest.mark.django_db
def test_create_payment_link_posts_the_expected_payload_and_returns_id_and_url(configured):
    task = services.enqueue_outbound(
        "razorpay",
        "create_payment_link",
        {
            "amount": "5000.00",
            "description": "Balance payment",
            "customer_name": "Priya Sharma",
            "customer_phone": "+919988776655",
            "reference_id": "deal-1",
        },
        idempotency_key="b",
    )
    response = {
        "id": "plink_abc123",
        "short_url": "https://rzp.io/i/abc123",
        "amount": 500000,
        "currency": "INR",
    }
    with patch("apps.integrations.providers.razorpay.urllib.request.build_opener") as build_opener:
        build_opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(
            response
        ).encode()
        reference, result = razorpay.create_payment_link(task)
        request = build_opener.return_value.open.call_args[0][0]
    assert reference == "plink_abc123"
    assert result == {"short_url": "https://rzp.io/i/abc123"}
    body = json.loads(request.data)
    assert body["amount"] == 500000  # paise
    assert body["currency"] == "INR"
    assert body["notify"] == {"sms": False, "email": False}
    assert request.get_header("Authorization", "").startswith("Basic ")
    redirect_handler = build_opener.call_args.args[0]
    assert isinstance(redirect_handler, razorpay._NoRedirect)
    assert redirect_handler.redirect_request(request, None, 302, "Found", {}, "https://attacker.example/") is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "response",
    [
        {"id": "plink_wrong", "short_url": "https://rzp.io/i/x", "amount": 400000, "currency": "INR"},
        {"id": "plink_wrong", "short_url": "https://rzp.io/i/x", "amount": 500000, "currency": "USD"},
        {"id": "plink_wrong", "short_url": None, "amount": 500000, "currency": "INR"},
        {"id": "plink_wrong", "short_url": "https://rzp.io.evil.example/i/x", "amount": 500000, "currency": "INR"},
    ],
)
def test_create_payment_link_requires_a_trusted_matching_provider_response(configured, response):
    task = services.enqueue_outbound(
        "razorpay",
        "create_payment_link",
        {"amount": "5000.00"},
        idempotency_key=f"invalid-response-{response['id']}-{response['currency']}",
    )
    with patch("apps.integrations.providers.razorpay.urllib.request.build_opener") as build_opener:
        build_opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(
            response
        ).encode()
        with pytest.raises(adapters.NeedsAttention):
            razorpay.create_payment_link(task)


@pytest.mark.django_db
def test_create_payment_link_does_not_log_provider_response_body(configured):
    task = services.enqueue_outbound(
        "razorpay",
        "create_payment_link",
        {"amount": "5000.00"},
        idempotency_key="http-error",
    )
    error = urllib.error.HTTPError(
        "https://api.razorpay.com/v1/payment_links",
        500,
        "Internal Server Error",
        {},
        None,
    )
    error.fp = io.BytesIO(b'{"customer_phone":"+919988776655","error":"private"}')
    with patch("apps.integrations.providers.razorpay.urllib.request.build_opener") as build_opener:
        build_opener.return_value.open.side_effect = error
        with pytest.raises(adapters.NeedsAttention) as raised:
            razorpay.create_payment_link(task)
    assert "+919988776655" not in str(raised.value)
    assert "private" not in str(raised.value)


@pytest.mark.django_db
def test_incomplete_provider_response_requires_manual_reconciliation(configured):
    task = services.enqueue_outbound(
        "razorpay",
        "create_payment_link",
        {"amount": "5000.00"},
        idempotency_key="incomplete-response",
    )
    with patch("apps.integrations.providers.razorpay.urllib.request.build_opener") as build_opener:
        build_opener.return_value.open.side_effect = http.client.IncompleteRead(b"partial", 20)
        with pytest.raises(adapters.NeedsAttention):
            razorpay.create_payment_link(task)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "amount",
    ["0", "-1.00", "1.001", "NaN", "invalid", "10000000000.00", "1e-1000000"],
)
def test_create_payment_link_rejects_invalid_amounts_before_network(amount, configured):
    task = services.enqueue_outbound(
        "razorpay",
        "create_payment_link",
        {"amount": amount},
        idempotency_key=f"invalid-{amount}",
    )
    with patch("apps.integrations.providers.razorpay.urllib.request.build_opener") as build_opener:
        with pytest.raises(ValueError):
            razorpay.create_payment_link(task)
    build_opener.assert_not_called()


# ------------------------------------------------------------------ webhook signature + event parsing


def test_verify_webhook_signature_accepts_a_correctly_signed_body(configured, settings):
    body = b'{"event": "payment_link.paid"}'
    signature = _sign(settings.RAZORPAY_WEBHOOK_SECRET, body)
    assert razorpay.verify_webhook_signature(body, signature) is True


def test_verify_webhook_signature_rejects_a_tampered_body(configured, settings):
    body = b'{"event": "payment_link.paid"}'
    signature = _sign(settings.RAZORPAY_WEBHOOK_SECRET, body)
    assert razorpay.verify_webhook_signature(b'{"event": "tampered"}', signature) is False


def test_verify_webhook_signature_rejects_a_missing_signature(configured):
    assert razorpay.verify_webhook_signature(b"{}", None) is False


def test_verify_webhook_signature_rejects_everything_without_a_configured_secret():
    assert razorpay.verify_webhook_signature(b"{}", "anything") is False


def _paid_payload(*, link_id="plink_abc123", payment_id="pay_xyz", amount_paise=500000, method="upi"):
    return {
        "event": "payment_link.paid",
        "payload": {
            "payment_link": {"entity": {"id": link_id, "amount": amount_paise, "currency": "INR", "status": "paid"}},
            "payment": {
                "entity": {
                    "id": payment_id,
                    "amount": amount_paise,
                    "currency": "INR",
                    "status": "captured",
                    "method": method,
                }
            },
        },
    }


def test_parse_webhook_event_extracts_the_paid_fields():
    parsed = razorpay.parse_webhook_event(_paid_payload())
    assert parsed == {
        "event_id": "payment_link.paid:pay_xyz",
        "payment_link_id": "plink_abc123",
        "payment_id": "pay_xyz",
        "amount": "5000.00",  # a string: this dict is stored as-is in InboundEvent.payload (JSONField)
        "currency": "INR",
        "link_currency": "INR",
        "payment_status": "captured",
        "link_status": "paid",
        "method": "upi",
    }


@pytest.mark.parametrize("event", ["payment_link.created", "payment_link.cancelled", "payment.failed"])
def test_parse_webhook_event_returns_none_for_events_this_integration_does_not_act_on(event):
    assert razorpay.parse_webhook_event({"event": event}) is None


@pytest.mark.parametrize(
    "entity, field, value",
    [
        ("payment", "amount", "not-an-integer"),
        ("payment", "amount", "500000.5"),
        ("payment", "id", ""),
        ("payment", "id", []),
        ("payment", "id", "p" * 51),
        ("payment_link", "id", ""),
        ("payment", "method", []),
    ],
)
def test_parse_webhook_event_rejects_malformed_payment_data(entity, field, value):
    payload = _paid_payload()
    payload["payload"][entity]["entity"][field] = value
    assert razorpay.parse_webhook_event(payload) is None


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"event": "payment_link.paid", "payload": []},
        {"event": "payment_link.paid", "payload": {"payment_link": [], "payment": {}}},
        {"event": "payment_link.paid", "payload": {"payment_link": {"entity": []}, "payment": {}}},
    ],
)
def test_parse_webhook_event_ignores_malformed_nested_shapes(payload):
    assert razorpay.parse_webhook_event(payload) is None


# ------------------------------------------------------------------ enqueue_razorpay_payment_link


@pytest.mark.django_db
def test_enqueue_razorpay_payment_link_is_idempotent_for_the_same_amount_and_balance(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    first = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    second = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    assert first.pk == second.pk
    assert OutboundTask.objects.filter(provider="razorpay").count() == 1


@pytest.mark.django_db
def test_enqueue_razorpay_payment_link_reuses_an_outstanding_link_after_a_manual_payment(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    first = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    Payment.objects.create(
        deal=deal,
        received_on=timezone.localdate(),
        amount=Decimal("1000.00"),
        method=Payment.Method.UPI,
        recorded_by=org["sales_a"],
    )
    second = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    assert first.pk == second.pk
    assert OutboundTask.objects.filter(provider="razorpay").count() == 1


@pytest.mark.django_db
def test_distinct_razorpay_links_reserve_the_same_deal_balance(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline, amount=Decimal("50000.00"))
    first = services.enqueue_razorpay_payment_link(deal, amount=Decimal("40000.00"))

    assert services.enqueue_razorpay_payment_link(deal, amount=Decimal("40000.00")).pk == first.pk
    with pytest.raises(services.RazorpayReconciliationError):
        services.enqueue_razorpay_payment_link(deal, amount=Decimal("20000.00"))
    second = services.enqueue_razorpay_payment_link(deal, amount=Decimal("10000.00"))
    assert second.pk != first.pk


@pytest.mark.django_db
def test_recording_manual_payment_cannot_spend_a_reserved_link_amount(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline, amount=Decimal("50000.00"))
    services.enqueue_razorpay_payment_link(deal, amount=Decimal("40000.00"))
    request = RequestFactory().post("/")
    request.user = org["sales_a"]

    with pytest.raises(sales_services.LeadActionError):
        sales_services.record_payment(
            request,
            deals_for(request.user),
            deal.pk,
            amount=Decimal("20000.00"),
            received_on=timezone.localdate(),
            method=Payment.Method.CASH,
        )
    payment, created = sales_services.record_payment(
        request,
        deals_for(request.user),
        deal.pk,
        amount=Decimal("10000.00"),
        received_on=timezone.localdate(),
        method=Payment.Method.CASH,
    )

    assert created is True
    assert payment.amount == Decimal("10000.00")


@pytest.mark.django_db
def test_correcting_or_cancelling_a_sale_cannot_invalidate_link_reservations(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline, amount=Decimal("50000.00"))
    services.enqueue_razorpay_payment_link(deal, amount=Decimal("40000.00"))
    request = RequestFactory().post("/")
    request.user = org["owner"]

    with pytest.raises(sales_services.LeadActionError):
        sales_services.correct_amount(
            request,
            deals_for(request.user),
            deal.pk,
            amount=Decimal("30000.00"),
            reason="Corrected amount",
        )
    with transaction.atomic():
        lead = deal.lead.__class__.objects.select_for_update().get(pk=deal.lead_id)
        locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
        locked_deal.lead = lead
        with pytest.raises(sales_services.LeadActionError):
            sales_services.cancel_deal_in_transaction(request, locked_deal, "Cancelled")


@pytest.mark.django_db
def test_webhook_payment_preserves_other_link_reservations(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline, amount=Decimal("50000.00"))
    first = services.enqueue_razorpay_payment_link(deal, amount=Decimal("40000.00"))
    first.mark_sent("plink_first")
    second = services.enqueue_razorpay_payment_link(deal, amount=Decimal("10000.00"))
    second.mark_sent("plink_second")

    services.apply_razorpay_payment(
        {
            "payment_link_id": "plink_first",
            "payment_id": "pay_first",
            "amount": "40000.00",
            "currency": "INR",
            "link_currency": "INR",
            "payment_status": "captured",
            "link_status": "paid",
            "method": "upi",
        }
    )

    services.apply_razorpay_payment(
        {
            "payment_link_id": "plink_second",
            "payment_id": "pay_second",
            "amount": "10000.00",
            "currency": "INR",
            "link_currency": "INR",
            "payment_status": "captured",
            "link_status": "paid",
            "method": "upi",
        }
    )
    assert Payment.objects.filter(deal=deal).count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize("amount", ["NaN", "1e-1000000", "10000000000.00"])
def test_enqueue_razorpay_payment_link_rejects_unrepresentable_amounts(org, travel_pipeline, amount):
    deal = make_deal(org, travel_pipeline)
    with pytest.raises(services.RazorpayReconciliationError):
        services.enqueue_razorpay_payment_link(deal, amount=amount)
    assert not OutboundTask.objects.filter(provider="razorpay").exists()


# ------------------------------------------------------------------ apply_razorpay_payment


@pytest.mark.django_db
def test_apply_razorpay_payment_records_a_payment_against_the_right_deal(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline, amount=Decimal("50000.00"))
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("20000.00"))
    task.mark_sent("plink_abc123")

    services.apply_razorpay_payment(
        {
            "payment_link_id": "plink_abc123",
            "payment_id": "pay_xyz",
            "amount": "20000.00",
            "currency": "INR",
            "link_currency": "INR",
            "payment_status": "captured",
            "link_status": "paid",
            "method": "upi",
        }
    )

    payment = Payment.objects.get(deal=deal)
    assert payment.amount == Decimal("20000.00")
    assert payment.method == Payment.Method.UPI
    assert payment.reference == "razorpay:pay_xyz"
    task.refresh_from_db()
    assert task.result["paid"] is True
    next_link = services.enqueue_razorpay_payment_link(deal, amount=Decimal("30000.00"))
    assert next_link.pk != task.pk


@pytest.mark.django_db
def test_apply_razorpay_payment_refuses_to_hide_an_overpayment(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline, amount=Decimal("50000.00"))
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("10000.00"))
    task.mark_sent("plink_over")
    Payment.objects.create(
        deal=deal,
        received_on=timezone.localdate(),
        amount=Decimal("45000.00"),
        method=Payment.Method.CASH,
        recorded_by=org["sales_a"],
    )

    with pytest.raises(services.RazorpayReconciliationError):
        services.apply_razorpay_payment(
            {
                "payment_link_id": "plink_over",
                "payment_id": "pay_over",
                "amount": "10000.00",
                "currency": "INR",
                "link_currency": "INR",
                "payment_status": "captured",
                "link_status": "paid",
                "method": "card",
            }
        )

    assert not Payment.objects.filter(deal=deal, reference="razorpay:pay_over").exists()


@pytest.mark.django_db
def test_apply_razorpay_payment_flags_a_paid_link_after_manual_settlement(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline, amount=Decimal("50000.00"))
    Payment.objects.create(
        deal=deal,
        received_on=timezone.localdate(),
        amount=Decimal("50000.00"),
        method=Payment.Method.CASH,
        recorded_by=org["sales_a"],
    )
    with pytest.raises(services.RazorpayReconciliationError):
        services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))

    assert Payment.objects.filter(deal=deal).count() == 1  # the webhook didn't add a duplicate


@pytest.mark.django_db
def test_apply_razorpay_payment_refuses_an_amount_different_from_the_link(org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("20000.00"))
    task.mark_sent("plink_abc123")

    with pytest.raises(services.RazorpayReconciliationError):
        services.apply_razorpay_payment(
            {
                "payment_link_id": "plink_abc123",
                "payment_id": "pay_xyz",
                "amount": "19000.00",
                "currency": "INR",
                "link_currency": "INR",
                "payment_status": "captured",
                "link_status": "paid",
                "method": "upi",
            }
        )

    assert not Payment.objects.filter(deal=deal).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "field, value",
    [
        ("currency", "USD"),
        ("link_currency", "USD"),
        ("payment_status", "authorized"),
        ("link_status", "created"),
    ],
)
def test_apply_razorpay_payment_refuses_unpaid_or_wrong_currency_events(org, travel_pipeline, field, value):
    deal = make_deal(org, travel_pipeline)
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("20000.00"))
    task.mark_sent("plink_abc123")
    event = {
        "payment_link_id": "plink_abc123",
        "payment_id": f"pay-invalid-{field}",
        "amount": "20000.00",
        "currency": "INR",
        "link_currency": "INR",
        "payment_status": "captured",
        "link_status": "paid",
        "method": "upi",
    }
    event[field] = value

    with pytest.raises(services.RazorpayReconciliationError):
        services.apply_razorpay_payment(event)

    assert not Payment.objects.filter(deal=deal).exists()


@pytest.mark.django_db
def test_apply_razorpay_payment_raises_when_no_matching_deal_is_found():
    with pytest.raises(services.RazorpayReconciliationError):
        services.apply_razorpay_payment(
            {
                "payment_link_id": "plink_unknown",
                "payment_id": "pay_1",
                "amount": "100.00",
                "currency": "INR",
                "link_currency": "INR",
                "payment_status": "captured",
                "link_status": "paid",
                "method": "upi",
            }
        )


# ------------------------------------------------------------------ inbound webhook (HTTP)


def _post_event(client, settings, payload):
    body = json.dumps(payload).encode()
    return client.post(
        reverse("razorpay_webhook:webhook"),
        data=body,
        content_type="application/json",
        HTTP_X_RAZORPAY_SIGNATURE=_sign(settings.RAZORPAY_WEBHOOK_SECRET, body),
    )


@pytest.mark.django_db
def test_webhook_rejects_an_unsigned_or_wrongly_signed_request(client, configured):
    response = client.post(reverse("razorpay_webhook:webhook"), data=b"{}", content_type="application/json")
    assert response.status_code == 403
    assert not InboundEvent.objects.exists()


@pytest.mark.django_db
def test_webhook_ignores_an_event_type_it_does_not_act_on(client, configured, settings):
    response = _post_event(client, settings, {"event": "payment_link.created"})
    assert response.status_code == 200
    assert not InboundEvent.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"event": "payment_link.paid", "payload": []},
        {"event": "payment_link.paid", "payload": {"payment_link": [], "payment": {}}},
    ],
)
def test_webhook_ignores_a_signed_malformed_payload(client, configured, settings, payload):
    response = _post_event(client, settings, payload)
    assert response.status_code == 200
    assert not InboundEvent.objects.exists()


@pytest.mark.django_db
def test_webhook_records_a_paid_event_exactly_once_even_if_razorpay_retries(
    client, configured, settings, org, travel_pipeline
):
    deal = make_deal(org, travel_pipeline)
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    task.mark_sent("plink_abc123")

    payload = _paid_payload()
    r1 = _post_event(client, settings, payload)
    r2 = _post_event(client, settings, payload)
    assert r1.status_code == r2.status_code == 200
    assert InboundEvent.objects.filter(provider="razorpay").count() == 1
    assert Payment.objects.filter(deal=deal).count() == 1


@pytest.mark.django_db
def test_webhook_can_reprocess_a_previously_unmatched_event(client, configured, settings, org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    payload = _paid_payload()
    first = _post_event(client, settings, payload)
    event = InboundEvent.objects.get(provider="razorpay")
    assert first.status_code == 200
    assert event.status == InboundEvent.Status.FAILED
    assert not Payment.objects.filter(deal=deal).exists()

    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    task.mark_sent("plink_abc123")
    retry = _post_event(client, settings, payload)

    event.refresh_from_db()
    assert retry.status_code == 200
    assert event.status == InboundEvent.Status.PROCESSED
    assert Payment.objects.filter(deal=deal, reference="razorpay:pay_xyz").count() == 1


@pytest.mark.django_db
def test_owner_can_retry_a_failed_razorpay_event(org, login, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    event, _created = services.record_inbound(
        "razorpay",
        "payment_link.paid:pay_xyz",
        {
            "payment_link_id": "plink_retry",
            "payment_id": "pay_xyz",
            "amount": "5000.00",
            "currency": "INR",
            "link_currency": "INR",
            "payment_status": "captured",
            "link_status": "paid",
            "method": "upi",
        },
    )
    event.status = InboundEvent.Status.FAILED
    event.error = "Temporary matching issue."
    event.save(update_fields=["status", "error"])
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    task.mark_sent("plink_retry")

    client = login(org["owner"])
    response = client.post(reverse("integrations:inbound_retry", args=[event.pk]))

    event.refresh_from_db()
    assert response.status_code == 302
    assert event.status == InboundEvent.Status.PROCESSED
    assert Payment.objects.filter(deal=deal, reference="razorpay:pay_xyz").exists()


@pytest.mark.django_db
def test_owner_can_release_a_link_reservation_after_confirmation(org, login, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("40000.00"))
    task.mark_sent("plink_check")
    client = login(org["owner"])

    response = client.post(
        reverse("integrations:payment_link_release", args=[task.pk]),
        {"confirm_provider_checked": "yes"},
    )

    task.refresh_from_db()
    assert response.status_code == 302
    assert task.result["reservation_released"] is True
    assert AuditEvent.objects.filter(action="payment_link.reservation_released", target_id=str(deal.lead_id)).exists()
    next_task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("50000.00"))
    assert next_task.pk != task.pk


@pytest.mark.django_db
def test_owner_can_adopt_an_existing_uncertain_link(org, login, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    task.status = OutboundTask.Status.NEEDS_ATTENTION
    task.last_error = "Check provider dashboard."
    task.save(update_fields=["status", "last_error"])
    client = login(org["owner"])

    response = client.post(
        reverse("integrations:payment_link_attach", args=[task.pk]),
        {
            "payment_link_id": "plink_adopted",
            "short_url": "https://rzp.io/i/adopted",
            "amount_verified": "on",
        },
    )

    task.refresh_from_db()
    assert response.status_code == 302
    assert task.status == OutboundTask.Status.SENT
    assert task.provider_reference == "plink_adopted"
    assert task.result["short_url"] == "https://rzp.io/i/adopted"
    assert task.result["adopted_after_manual_check"] is True
    assert AuditEvent.objects.filter(action="payment_link.adopted", target_id=str(deal.lead_id)).exists()


@pytest.mark.django_db
def test_owner_cannot_adopt_the_same_link_for_two_tasks(org, login, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    first = services.enqueue_razorpay_payment_link(deal, amount=Decimal("5000.00"))
    first.status = OutboundTask.Status.NEEDS_ATTENTION
    first.save(update_fields=["status"])
    second = services.enqueue_razorpay_payment_link(deal, amount=Decimal("6000.00"))
    second.status = OutboundTask.Status.NEEDS_ATTENTION
    second.save(update_fields=["status"])
    client = login(org["owner"])

    client.post(
        reverse("integrations:payment_link_attach", args=[first.pk]),
        {
            "payment_link_id": "plink_duplicate",
            "short_url": "https://rzp.io/i/duplicate",
            "amount_verified": "on",
        },
    )
    response = client.post(
        reverse("integrations:payment_link_attach", args=[second.pk]),
        {
            "payment_link_id": "plink_duplicate",
            "short_url": "https://rzp.io/i/duplicate",
            "amount_verified": "on",
        },
    )

    assert response.status_code == 302
    second.refresh_from_db()
    assert second.status == OutboundTask.Status.NEEDS_ATTENTION


@pytest.mark.django_db
def test_sales_user_cannot_release_a_razorpay_link_reservation(org, login, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    task = services.enqueue_razorpay_payment_link(deal, amount=Decimal("1000.00"))
    task.mark_sent("plink_private")
    client = login(org["sales_a"])

    response = client.post(
        reverse("integrations:payment_link_release", args=[task.pk]),
        {"confirm_provider_checked": "yes"},
    )

    assert response.status_code == 403
    task.refresh_from_db()
    assert not task.result.get("reservation_released")


@pytest.mark.django_db
def test_owner_cannot_retry_a_sent_outbox_task(login, org):
    task = services.enqueue_outbound("email", "send", {}, idempotency_key="already-sent")
    task.mark_sent("sent-reference")
    client = login(org["owner"])

    response = client.post(reverse("integrations:outbox_retry", args=[task.pk]))

    assert response.status_code == 404
    task.refresh_from_db()
    assert task.status == OutboundTask.Status.SENT


@pytest.mark.django_db
def test_sales_user_cannot_retry_a_razorpay_event(org, login):
    event, _created = services.record_inbound("razorpay", "payment_link.paid:private", {})
    event.status = InboundEvent.Status.FAILED
    event.save(update_fields=["status"])

    client = login(org["sales_a"])
    response = client.post(reverse("integrations:inbound_retry", args=[event.pk]))

    assert response.status_code == 403


@pytest.mark.django_db
def test_scoped_user_can_queue_a_payment_link_and_see_the_sent_url(configured, login, org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    staff_client = login(org["sales_a"])
    response = staff_client.post(
        reverse("integrations:payment_link", args=[deal.lead_id]),
        {"amount": "5000.00"},
    )

    assert response.status_code == 302
    task = OutboundTask.objects.get(provider="razorpay", object_id=deal.pk)
    assert task.payload["amount"] == "5000.00"

    task.mark_sent("plink_abc123", {"short_url": "https://rzp.io/i/abc123"})
    detail = staff_client.get(reverse("leads:detail", args=[deal.lead_id]))
    assert detail.status_code == 200
    assert b"https://rzp.io/i/abc123" in detail.content


@pytest.mark.django_db
def test_scoped_user_cannot_queue_a_link_above_pending_balance(configured, login, org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    staff_client = login(org["sales_a"])

    response = staff_client.post(
        reverse("integrations:payment_link", args=[deal.lead_id]),
        {"amount": "50001.00"},
    )

    assert response.status_code == 302
    assert not OutboundTask.objects.filter(provider="razorpay").exists()


@pytest.mark.django_db
def test_sales_user_cannot_queue_a_payment_link_for_an_out_of_scope_deal(login, org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    other_client = login(org["sales_b"])

    response = other_client.post(
        reverse("integrations:payment_link", args=[deal.lead_id]),
        {"amount": "1000.00"},
    )

    assert response.status_code == 404
    assert not OutboundTask.objects.filter(provider="razorpay").exists()


@pytest.mark.django_db
def test_payment_link_is_not_queued_when_razorpay_is_disabled(login, org, travel_pipeline):
    deal = make_deal(org, travel_pipeline)
    staff_client = login(org["sales_a"])

    response = staff_client.post(
        reverse("integrations:payment_link", args=[deal.lead_id]),
        {"amount": "5000.00"},
    )

    assert response.status_code == 302
    assert not OutboundTask.objects.filter(provider="razorpay").exists()


@pytest.mark.django_db
def test_webhook_logs_a_failure_without_breaking_the_response_when_the_deal_is_unknown(client, configured, settings):
    response = _post_event(client, settings, _paid_payload(link_id="plink_never_sent"))
    assert response.status_code == 200
    event = InboundEvent.objects.get(provider="razorpay")
    assert event.status == InboundEvent.Status.FAILED
