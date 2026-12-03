from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.reports.selectors import summary
from apps.sales.models import Payment
from apps.sales.selectors import balance_of
from apps.travel.models import HotelReservation, ManualTravelService, VoucherVersion
from apps.travel.tests.test_hotel_reservations import hotel_trip as hotel_trip
from apps.travel.tests.test_hotel_reservations import payload
from conftest import make_lead

pytestmark = pytest.mark.django_db


@pytest.fixture
def reservations(hotel_trip):
    actor, lead, booking = hotel_trip["sales_a"], hotel_trip["lead"], hotel_trip["booking"]
    hotel = HotelReservation.objects.create(booking=booking, created_by=actor, **payload(status="confirmed"))
    start = timezone.now() + timedelta(days=30)
    flight = ManualTravelService.objects.create(
        lead=lead,
        created_by=actor,
        kind="flight",
        status="confirmed",
        provider="Example Airline",
        origin="Mumbai",
        destination="Goa",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
    )
    voucher = VoucherVersion.objects.create(
        hotel=hotel,
        number=f"TV-H-{hotel.pk:06d}",
        version=1,
        issued_by=actor,
        issued_at=timezone.now(),
        pdf=b"%PDF-saved",
        snapshot={},
    )
    payment = Payment.objects.create(
        deal=booking.deal,
        amount=Decimal("10000.00"),
        received_on=timezone.localdate(),
        recorded_by=actor,
    )
    return hotel, flight, voucher, payment


def url(trip, action):
    return reverse(f"travel:{action}", args=[trip["lead"].pk])


def cancel(client, trip, **overrides):
    return client.post(
        url(trip, "cancel_booking"),
        {
            "reason": "Customer asked to cancel",
            "supplier_penalty": "3000.00",
            "eligible_amount": "7000.00",
        }
        | overrides,
    )


def refund_action(client, trip, action, **fields):
    return client.post(url(trip, "refund_action"), {"action": action, **fields})


def test_cancel_propagates_and_replay_preserves_original_records(client, hotel_trip, reservations):
    from apps.travel.models import TravelCancellation, TravelRefund

    hotel, flight, voucher, payment = reservations
    client.force_login(hotel_trip["manager_a"])
    assert cancel(client, hotel_trip).status_code == 302
    assert cancel(client, hotel_trip, reason="Changed replay", eligible_amount="999.00").status_code == 302
    for record in (hotel_trip["booking"], hotel_trip["booking"].deal, hotel, flight):
        record.refresh_from_db()
        assert record.status == "cancelled"
    cancellation = TravelCancellation.objects.get()
    assert cancellation.reason == "Customer asked to cancel"
    assert cancellation.supplier_penalty == Decimal("3000")
    refund = TravelRefund.objects.get()
    assert refund.amount == Decimal("7000") and refund.status == "pending"
    assert AuditEvent.objects.filter(action="travel.booking_cancelled").count() == 1
    assert not Payment.objects.get(pk=payment.pk).is_void
    assert balance_of(payment.deal) == (Decimal("10000"), Decimal("0"))
    response = client.get(reverse("travel:voucher_pdf", args=[voucher.pk]))
    assert response.content == b"%PDF-saved"
    assert response["X-Voucher-Status"] == "cancelled"


def test_refund_requires_owner_review_and_counts_only_recorded_payout(client, hotel_trip, reservations):
    from apps.travel.models import TravelRefund

    today = timezone.localdate()
    client.force_login(hotel_trip["manager_a"])
    cancel(client, hotel_trip)
    payout = {"paid_on": today.isoformat(), "reference": "REFUND-42"}
    assert refund_action(client, hotel_trip, "approve").status_code == 404
    assert refund_action(client, hotel_trip, "record_paid", **payout).status_code == 302
    assert TravelRefund.objects.get().status == "pending"
    client.force_login(hotel_trip["owner"])
    assert refund_action(client, hotel_trip, "approve").status_code == 302
    assert refund_action(client, hotel_trip, "approve").status_code == 302
    assert summary(hotel_trip["owner"], today, today)["refunded"] == 0
    assert summary(hotel_trip["owner"], today, today)["refunds_due"] == Decimal("7000")
    client.force_login(hotel_trip["manager_a"])
    assert refund_action(client, hotel_trip, "record_paid", **payout).status_code == 302
    assert refund_action(client, hotel_trip, "record_paid", **payout).status_code == 302
    assert TravelRefund.objects.get().status == "paid"
    assert AuditEvent.objects.filter(action="travel.refund_approved").count() == 1
    assert AuditEvent.objects.filter(action="travel.refund_paid").count() == 1
    metrics = summary(hotel_trip["owner"], today, today)
    assert (metrics["received"], metrics["refunded"], metrics["net_received"], metrics["pending"]) == (
        Decimal("10000"),
        Decimal("7000"),
        Decimal("3000"),
        Decimal("0"),
    )
    assert summary(hotel_trip["manager_b"], today, today)["refunded"] == 0


@pytest.mark.parametrize("role", ["manager_b", "sales_a", "sales_b"])
def test_refund_and_cancellation_mutations_are_scoped(client, hotel_trip, reservations, role):
    client.force_login(hotel_trip["owner"])
    cancel(client, hotel_trip)
    client.force_login(hotel_trip[role])
    assert cancel(client, hotel_trip).status_code == 404
    assert client.get(url(hotel_trip, "cancellation_detail")).status_code == 404
    assert refund_action(client, hotel_trip, "record_paid").status_code == 404


def test_invalid_eligibility_and_audit_failure_roll_back(client, hotel_trip, reservations, monkeypatch):
    from apps.travel import booking_services
    from apps.travel.models import TravelCancellation, TravelRefund

    client.force_login(hotel_trip["owner"])
    assert cancel(client, hotel_trip, eligible_amount="10000.01").status_code == 302
    assert not TravelCancellation.objects.exists()

    def fail(*args, **kwargs):
        raise RuntimeError("audit write failed")

    monkeypatch.setattr(booking_services, "record_event", fail)
    with pytest.raises(RuntimeError, match="audit write failed"):
        cancel(client, hotel_trip)
    assert not TravelCancellation.objects.exists() and not TravelRefund.objects.exists()
    for record in (hotel_trip["booking"], hotel_trip["booking"].deal, *reservations[:2]):
        record.refresh_from_db()
    assert hotel_trip["booking"].status == reservations[0].status == reservations[1].status == "confirmed"
    assert hotel_trip["booking"].deal.is_active
    assert not AuditEvent.objects.filter(action="deal.cancelled").exists()


def test_requires_trip_end_and_completes_only_confirmed_reservations(client, hotel_trip, reservations):
    hotel, flight, _, _ = reservations
    booking = hotel_trip["booking"]
    today = timezone.localdate()
    booking.trip_start, booking.trip_end = today - timedelta(days=4), today
    booking.save()
    client.force_login(hotel_trip["sales_a"])
    client.post(url(hotel_trip, "complete_trip"))
    booking.refresh_from_db()
    assert booking.status == "confirmed"
    booking.trip_end = today - timedelta(days=1)
    booking.save()
    client.post(url(hotel_trip, "complete_trip"))
    booking.refresh_from_db()
    assert booking.status == "confirmed"  # recorded reservations are still in the future
    hotel.check_in, hotel.check_out = booking.trip_start, booking.trip_end
    hotel.save()
    flight.starts_at, flight.ends_at = timezone.now() - timedelta(days=2), timezone.now() - timedelta(days=1)
    flight.save()
    for _ in range(2):
        client.post(url(hotel_trip, "complete_trip"))
    for record in (booking, hotel, flight):
        record.refresh_from_db()
        assert record.status == "completed"
    assert AuditEvent.objects.filter(action="travel.trip_completed").count() == 1


def test_open_enquiry_cancellation_closes_manual_work_and_prevents_reopen(client, hotel_trip):
    from apps.travel.models import TravelCancellation, TravelRefund

    original = hotel_trip["lead"]
    lead = make_lead(original.customer, original.pipeline)
    trip = hotel_trip | {"lead": lead}
    start = timezone.now() + timedelta(days=5)
    service = ManualTravelService.objects.create(
        lead=lead,
        created_by=hotel_trip["sales_a"],
        kind="transport",
        status="requested",
        provider="Shuttle",
        origin="Airport",
        destination="Hotel",
        starts_at=start,
        transport_type="pickup",
    )
    client.force_login(hotel_trip["manager_a"])
    assert cancel(client, trip, eligible_amount="0").status_code == 302
    assert client.post(reverse("sales:reopen", args=[lead.pk])).status_code == 302
    lead.refresh_from_db()
    service.refresh_from_db()
    assert lead.status == "lost" and service.status == "cancelled"
    assert TravelCancellation.objects.get(lead=lead).eligible_amount == 0
    assert not TravelRefund.objects.exists()
    assert client.get(reverse("travel:service_add", args=[lead.pk, "transport"])).status_code == 404


def test_late_assessment_and_void_guard_respect_refund_status(client, hotel_trip, reservations):
    from apps.travel.models import TravelCancellation, TravelRefund

    client.force_login(hotel_trip["manager_a"])
    cancel(client, hotel_trip, supplier_penalty="", eligible_amount="")
    assert not TravelRefund.objects.exists()
    assert client.get(url(hotel_trip, "cancellation_detail")).status_code == 200
    for _ in range(2):
        refund_action(client, hotel_trip, "assess", supplier_penalty="3000", eligible_amount="7000")
    assert TravelCancellation.objects.get().eligible_amount == Decimal("7000")
    refund = TravelRefund.objects.get()
    payment = reservations[-1]
    void_url = reverse("sales:void_payment", args=[payment.pk])
    client.post(void_url, {"reason": "Incorrect original entry"})
    payment.refresh_from_db()
    assert not payment.is_void
    client.force_login(hotel_trip["owner"])
    refund_action(client, hotel_trip, "approve")
    refund_action(client, hotel_trip, "reject", note="External payout was never started.")
    refund.refresh_from_db()
    assert refund.status == "rejected"
    assert AuditEvent.objects.filter(action="travel.refund_approved").count() == 1
    assert AuditEvent.objects.filter(action="travel.refund_rejected").count() == 1
    refund_action(client, hotel_trip, "record_paid", paid_on=timezone.localdate(), reference="REFUND-42")
    client.post(void_url, {"reason": "Incorrect original entry"})
    payment.refresh_from_db()
    refund.refresh_from_db()
    assert payment.is_void and refund.status == "rejected"


@pytest.mark.django_db(transaction=True)
def test_concurrent_refund_payout_replays_write_one_audit_event(client, rf, hotel_trip, reservations):
    from apps.leads.selectors import leads_for
    from apps.travel.models import TravelRefund
    from apps.travel.refunds import record_paid
    from apps.travel.tests.test_booking import _concurrent

    client.force_login(hotel_trip["owner"])
    cancel(client, hotel_trip)
    refund_action(client, hotel_trip, "approve")

    def payout():
        request = rf.post("/")
        request.user = hotel_trip["manager_a"]
        return record_paid(
            request, leads_for(request.user), hotel_trip["lead"].pk, paid_on=timezone.localdate(), reference="PAID-ONCE"
        )

    assert _concurrent([payout, payout]) == ["ok", "ok"]
    assert TravelRefund.objects.get().reference == "PAID-ONCE"
    assert AuditEvent.objects.filter(action="travel.refund_paid").count() == 1


def test_same_payout_reference_cannot_settle_two_refunds(client, hotel_trip, reservations):
    from apps.travel.models import TravelRefund
    from apps.travel.tests.test_booking import _booked_lead

    today = timezone.localdate()
    next_lead, next_deal = _booked_lead(hotel_trip, hotel_trip["lead"].pipeline, "+919800003041")
    Payment.objects.create(deal=next_deal, amount=Decimal("7000"), received_on=today, recorded_by=hotel_trip["sales_a"])
    second_trip = hotel_trip | {"lead": next_lead}
    client.force_login(hotel_trip["owner"])
    for trip in (hotel_trip, second_trip):
        cancel(client, trip)
        refund_action(client, trip, "approve")
    refund_action(client, hotel_trip, "record_paid", paid_on=today, reference="Provider-42")
    response = refund_action(client, second_trip, "record_paid", paid_on=today, reference="provider-42")
    assert response.status_code == 302
    assert TravelRefund.objects.get(cancellation__lead=next_lead).status == "approved"
    assert TravelRefund.objects.filter(status="paid").count() == 1
