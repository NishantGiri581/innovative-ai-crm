from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.integrations.models import InboundEvent, OutboundTask
from apps.sales.models import Payment
from apps.travel.models import Quotation
from apps.travel.tests.test_hotel_reservations import hotel_trip as hotel_trip
from conftest import make_lead

pytestmark = pytest.mark.django_db


@pytest.fixture
def bill(hotel_trip):
    deal = hotel_trip["booking"].deal
    deal.amount = Decimal("11800")
    deal.save(update_fields=["amount"])
    business = hotel_trip["branch_a"].business
    business.address = "1 Agency Road, Mumbai"
    business.gst_mode = "gst"
    business.gstin = "27ABCDE1234F1Z5"
    business.gst_rate = Decimal("18.00")
    business.gst_sac = "998555"
    business.save()
    return hotel_trip


def invoice_url(trip):
    return reverse("travel:invoice", args=[trip["lead"].pk])


def issue(client, trip, **overrides):
    return client.post(
        invoice_url(trip),
        {
            "due_on": timezone.localdate() + timedelta(days=20),
            "place_of_supply": "27",
            "billing_address": "7 Guest Road, Mumbai",
        }
        | overrides,
    )


def reconcile(client, trip, payment):
    return client.post(reverse("travel:invoice_reconcile", args=[trip["lead"].pk]), {"payment": payment.pk})


@pytest.mark.parametrize(("state", "cgst", "sgst", "igst"), [("27", 900, 900, 0), ("30", 0, 0, 1800)])
def test_gst_splits_and_invoice_numbers_are_frozen(client, bill, state, cgst, sgst, igst):
    from apps.travel.models import TravelInvoice

    client.force_login(bill["manager_a"])
    assert issue(client, bill, place_of_supply=state).status_code == 302
    invoice = TravelInvoice.objects.get()
    assert invoice.number.startswith("INV") and len(invoice.number) <= 16
    assert (invoice.taxable_amount, invoice.cgst, invoice.sgst, invoice.igst, invoice.total) == (
        10000,
        cgst,
        sgst,
        igst,
        11800,
    )
    assert issue(client, bill, place_of_supply=state).status_code == 302
    assert TravelInvoice.objects.count() == 1
    with pytest.raises(DatabaseError), transaction.atomic():
        TravelInvoice.objects.filter(pk=invoice.pk).update(number="REPLACED")
    with pytest.raises(DatabaseError), transaction.atomic():
        TravelInvoice.objects.filter(pk=invoice.pk).delete()


def test_gst_and_approved_quotation_mismatches_reject_issue(client, bill):
    from apps.travel.models import TravelInvoice

    client.force_login(bill["owner"])
    deal = bill["booking"].deal
    deal.amount = Decimal("11800.01")
    deal.save(update_fields=["amount"])
    assert issue(client, bill).status_code == 200
    assert not TravelInvoice.objects.exists()
    quote = Quotation.objects.create(
        lead=bill["lead"],
        version=1,
        currency="INR",
        subtotal=Decimal("10001"),
        tax=Decimal("1799.01"),
        grand_total=deal.amount,
        valid_until=timezone.localdate(),
        status="accepted",
        approved_at=timezone.now(),
        approved_by_name="Customer",
        created_by=bill["owner"],
    )
    assert issue(client, bill, quotation=quote.pk).status_code == 200
    assert not TravelInvoice.objects.exists()


def test_installment_schedule_and_exact_payment_replay(client, bill):
    from apps.travel.models import InvoicePayment, TravelInvoice

    client.force_login(bill["manager_a"])
    today = timezone.localdate()
    due = today + timedelta(days=20)
    assert issue(client, bill, installments=f"{today} | 4000\n{due} | 7799.99").status_code == 200
    assert not TravelInvoice.objects.exists()
    assert issue(client, bill, installments=f"{today} | 4000\n{due} | 7800").status_code == 302
    deal = bill["booking"].deal
    payment = Payment.objects.create(
        deal=deal,
        received_on=today,
        amount=Decimal("5000"),
        recorded_by=bill["sales_a"],
    )
    for _ in range(2):
        assert reconcile(client, bill, payment).status_code == 302
    reconciliation = InvoicePayment.objects.get()
    assert list(reconciliation.allocations.order_by("installment__position").values_list("amount", flat=True)) == [
        Decimal("4000"),
        Decimal("1000"),
    ]
    assert AuditEvent.objects.filter(action="travel.invoice_payment_applied").count() == 1
    assert b"Partially paid" in client.get(invoice_url(bill)).content
    extra = Payment.objects.create(deal=deal, received_on=today, amount=Decimal("6800.01"), recorded_by=bill["sales_a"])
    assert reconcile(client, bill, extra).status_code == 302
    assert InvoicePayment.objects.count() == 1


@pytest.mark.parametrize(("role", "view"), [("sales_a", 200), ("sales_a2", 404), ("manager_b", 404)])
def test_scoped_invoice_view_and_finance_permissions(client, bill, role, view):
    client.force_login(bill["owner"])
    issue(client, bill)
    payment = Payment.objects.create(
        deal=bill["booking"].deal,
        received_on=timezone.localdate(),
        amount=500,
        recorded_by=bill["sales_a"],
    )
    client.force_login(bill[role])
    assert client.get(invoice_url(bill)).status_code == view
    assert issue(client, bill).status_code == 404
    assert reconcile(client, bill, payment).status_code == 404


def test_razorpay_uses_matching_local_ledger_evidence_only(client, bill):
    from apps.travel.models import InvoicePayment

    client.force_login(bill["owner"])
    assert issue(client, bill).status_code == 302
    deal = bill["booking"].deal
    payment = Payment.objects.create(
        deal=deal,
        amount=1000,
        received_on=timezone.localdate(),
        recorded_by=bill["sales_a"],
        reference="razorpay:pay_phase24",
    )
    task = OutboundTask.objects.create(
        provider="razorpay",
        kind="create_payment_link",
        provider_reference="plink_phase24",
        content_type=ContentType.objects.get_for_model(deal),
        object_id=deal.pk,
        status="sent",
        result={"paid": True},
        payload={"amount": "1000.00", "currency": "INR"},
        idempotency_key="phase24-probe",
    )
    event = InboundEvent.objects.create(
        provider="razorpay",
        external_event_id="evt_phase24",
        status="processed",
        payload={
            "payment_id": "pay_phase24",
            "payment_link_id": task.provider_reference,
            "amount": "999.99",
            "currency": "INR",
            "link_currency": "INR",
            "payment_status": "captured",
            "link_status": "paid",
            "method": "upi",
        },
    )
    reconcile(client, bill, payment)
    assert not InvoicePayment.objects.exists()
    event.payload["amount"] = "1000.00"
    event.save(update_fields=["payload"])
    reconcile(client, bill, payment)
    assert InvoicePayment.objects.get().razorpay_event == event
    assert Payment.objects.count() == 1


def test_accepted_quote_invoice_sets_booking_amount_boundary(client, bill):
    from django.test import RequestFactory

    from apps.leads.selectors import leads_for
    from apps.leads.services import LeadActionError
    from apps.travel.booking_services import confirm_booking
    from apps.travel.models import TravelInvoice

    lead = make_lead(bill["lead"].customer, bill["lead"].pipeline)
    quote = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        subtotal=Decimal("10000"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        valid_until=timezone.localdate(),
        status="accepted",
        approved_by_name="Customer",
        approved_at=timezone.now(),
        created_by=bill["owner"],
    )
    client.force_login(bill["owner"])
    assert issue(client, bill | {"lead": lead}, quotation=quote.pk).status_code == 302
    invoice = TravelInvoice.objects.get()
    assert invoice.quotation == quote
    request = RequestFactory().post("/")
    request.user = bill["owner"]
    today = timezone.localdate()
    dates = {"trip_start": today, "trip_end": today, "won_on": today, "travellers": 1}
    with pytest.raises(LeadActionError, match="issued invoice"):
        confirm_booking(request, leads_for(request.user), lead.pk, amount=Decimal("11800.01"), **dates)
    booking = confirm_booking(request, leads_for(request.user), lead.pk, amount=invoice.total, **dates)
    assert booking.deal.lead.travel_invoice.pk == invoice.pk
    assert booking.deal.lead.travel_invoice.installments.count() == 1


def test_voided_receipt_keeps_application_history_but_reopens_invoice(client, bill, monkeypatch):
    from apps.travel.models import InvoicePayment, TravelInvoice

    client.force_login(bill["owner"])
    assert issue(client, bill).status_code == 302
    invoice = TravelInvoice.objects.get()
    payment = Payment.objects.create(
        deal=bill["booking"].deal, amount=invoice.total, received_on=timezone.localdate(), recorded_by=bill["sales_a"]
    )
    reconcile(client, bill, payment)
    assert client.get(invoice_url(bill)).context["status"] == "Paid"
    response = client.post(reverse("sales:void_payment", args=[payment.pk]), {"reason": "Receipt was entered twice"})
    assert response.status_code == 302
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: invoice.due_on + timedelta(days=1))
    detail = client.get(invoice_url(bill))
    assert detail.context["status"] == "Overdue"
    assert detail.context["outstanding"] == invoice.total
    assert InvoicePayment.objects.get().payment.is_void


def test_odd_paise_cannot_be_split_into_local_gst(client, bill):
    from apps.travel.models import InvoiceSeries, TravelInvoice

    deal = bill["booking"].deal
    deal.amount = Decimal("118.59")  # Exact INR 100.50 base and INR 18.09 GST, with no exact equal split.
    deal.save(update_fields=["amount"])
    client.force_login(bill["owner"])
    assert issue(client, bill, place_of_supply="27").status_code == 200
    assert not InvoiceSeries.objects.exists()
    assert issue(client, bill, place_of_supply="30").status_code == 302
    assert TravelInvoice.objects.get().igst == Decimal("18.09")


@pytest.mark.django_db(transaction=True)
def test_concurrent_invoice_numbering_and_payment_application(client, bill):
    from django.test import Client

    from apps.travel.models import InvoicePayment, TravelInvoice
    from apps.travel.tests.test_booking import _booked_lead, _concurrent

    lead, deal = _booked_lead(bill, bill["lead"].pipeline, "+919800002402")
    deal.amount = Decimal("11800")
    deal.save(update_fields=["amount"])

    def issue_on_thread(trip):
        browser = Client()
        browser.force_login(bill["owner"])
        assert issue(browser, trip).status_code == 302

    assert _concurrent([lambda: issue_on_thread(bill), lambda: issue_on_thread(bill | {"lead": lead})]) == ["ok", "ok"]
    numbers = list(TravelInvoice.objects.order_by("number").values_list("number", flat=True))
    assert [number.rsplit("-", 1)[-1] for number in numbers] == ["000001", "000002"]
    payment = Payment.objects.create(
        deal=deal,
        amount=1000,
        received_on=timezone.localdate(),
        recorded_by=bill["sales_a"],
    )

    def apply_on_thread():
        browser = Client()
        browser.force_login(bill["owner"])
        assert reconcile(browser, bill | {"lead": lead}, payment).status_code == 302

    assert _concurrent([apply_on_thread, apply_on_thread]) == ["ok", "ok"]
    assert InvoicePayment.objects.count() == 1
    assert AuditEvent.objects.filter(action="travel.invoice_payment_applied").count() == 1


def test_existing_razorpay_inbox_and_payment_ledger_reconcile_offline(client, bill):
    from apps.integrations.services import enqueue_razorpay_payment_link, process_razorpay_event
    from apps.travel.models import InvoicePayment

    client.force_login(bill["owner"])
    assert issue(client, bill).status_code == 302
    deal = bill["booking"].deal
    link = enqueue_razorpay_payment_link(deal, amount=Decimal("2500.00"))
    # Populate the local outbox result without calling a provider adapter.
    link.mark_sent(provider_reference="plink_offline_test")
    event = InboundEvent.objects.create(
        provider="razorpay",
        external_event_id="payment_link.paid:pay_offline_test",
        payload={
            "payment_link_id": "plink_offline_test",
            "payment_id": "pay_offline_test",
            "amount": "2500.00",
            "currency": "INR",
            "link_currency": "INR",
            "payment_status": "captured",
            "link_status": "paid",
            "method": "upi",
        },
    )
    assert process_razorpay_event(event.pk)
    assert not process_razorpay_event(event.pk)
    payment = Payment.objects.get()
    assert payment.amount == Decimal("2500.00") and reconcile(client, bill, payment).status_code == 302
    assert InvoicePayment.objects.get().razorpay_event_id == event.pk
    assert Payment.objects.count() == 1


def test_unregistered_billing_requires_explicit_owner_configuration(client, hotel_trip):
    from apps.travel.models import TravelInvoice

    client.force_login(hotel_trip["owner"])
    assert issue(client, hotel_trip, place_of_supply="").status_code == 200
    profile = reverse("organizations:business")
    client.force_login(hotel_trip["manager_a"])
    assert client.post(profile, {"name": "No GST", "vertical": "travel", "gst_mode": "none"}).status_code == 403
    client.force_login(hotel_trip["owner"])
    assert client.post(profile, {"name": "No GST", "vertical": "travel", "gst_mode": "none"}).status_code == 302
    assert issue(client, hotel_trip, place_of_supply="").status_code == 302
    invoice = TravelInvoice.objects.get()
    assert invoice.taxable_amount == invoice.total and not (invoice.cgst or invoice.sgst or invoice.igst)
