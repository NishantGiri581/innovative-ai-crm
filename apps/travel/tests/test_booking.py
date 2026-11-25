import datetime as dt
import threading
import uuid
from decimal import Decimal

import pytest
from django.db import IntegrityError, close_old_connections, connection
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.followups.models import FollowUp
from apps.leads.models import Lead
from apps.leads.selectors import leads_for
from apps.sales.models import Deal, Payment
from apps.sales.selectors import balance_of
from apps.sales.services import AlreadyClosed
from apps.travel import booking_services
from apps.travel.models import TravelBooking, TravelEnquiry
from conftest import make_customer, make_lead

TODAY = timezone.localdate()
START = TODAY + dt.timedelta(days=30)
END = START + dt.timedelta(days=4)


def fmt(value):
    return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M")


@pytest.fixture
def trip(org, travel_pipeline):
    rahul = make_customer("Rahul Verma", "+919876501234", org["branch_a"], org["sales_a"])
    return {**org, "pipeline": travel_pipeline, "rahul": rahul}


def _travel_lead(t, **kw):
    lead = make_lead(t["rahul"], t["pipeline"], requirement="Goa package", **kw)
    TravelEnquiry.objects.create(
        lead=lead,
        destination="Goa",
        travel_start=START,
        travel_end=END,
        travellers=4,
        quoted_amount=Decimal("45000"),
        quote_shared_on=TODAY,
    )
    return lead


def _confirm(client, lead, **overrides):
    data = {
        "reference": "",
        "amount": "45000",
        "trip_start": START.isoformat(),
        "trip_end": END.isoformat(),
        "travellers": "4",
        "won_on": TODAY.isoformat(),
    }
    data.update(overrides)
    return client.post(reverse("travel:confirm_booking", args=[lead.pk]), data)


def _pay(client, deal, amount="10000", **overrides):
    data = {"amount": amount, "received_on": TODAY.isoformat(), "method": "upi", "creation_token": str(uuid.uuid4())}
    data.update(overrides)
    return client.post(reverse("sales:add_payment", args=[deal.pk]), data)


# ---------- the demo flow ----------


@pytest.mark.django_db
def test_rahul_goa_enquiry_quote_followup_booking_advance(client, trip):
    """Travel enquiry → quote ₹45,000 → follow-up → confirmed booking → ₹10,000 advance → ₹35,000 pending."""
    client.force_login(trip["sales_a"])
    create_url = reverse("leads:create") + f"?customer={trip['rahul'].pk}&pipeline={trip['pipeline'].pk}"
    r = client.post(
        create_url,
        {
            "source": "whatsapp",
            "requirement": "Goa family package",
            "creation_token": str(uuid.uuid4()),
            "branch": trip["branch_a"].pk,
            "travel-destination": "Goa",
            "travel-departure_city": "Mumbai",
            "travel-travel_start": START.isoformat(),
            "travel-travel_end": END.isoformat(),
            "travel-travellers": "4",
            "travel-budget": "50000",
        },
    )
    assert r.status_code == 302
    lead = Lead.objects.get(customer=trip["rahul"])

    client.post(
        reverse("leads:record_quote", args=[lead.pk]),
        {"quoted_amount": "45000", "quote_currency": "INR", "quote_shared_on": TODAY.isoformat()},
    )
    client.post(
        reverse("followups:contact", args=[lead.pk]),
        {
            "channel": "whatsapp",
            "outcome": "callback",
            "next_due_at": fmt(timezone.now() + dt.timedelta(days=1)),
            "next_channel": "call",
        },
    )
    lead.refresh_from_db()
    assert lead.stage.key == "quote_shared"
    assert FollowUp.objects.filter(lead=lead, status="pending").exists()

    page = client.get(reverse("travel:confirm_booking", args=[lead.pk]))
    assert page.context["form"].initial["amount"] == Decimal("45000.00")  # prefilled from the INR quote
    assert _confirm(client, lead).status_code == 302

    lead.refresh_from_db()
    booking = TravelBooking.objects.select_related("deal").get(deal__lead=lead)
    assert lead.status == "won" and lead.stage.key == "booking_confirmed"
    assert booking.status == "confirmed" and booking.destination == "Goa" and booking.travellers == 4
    assert booking.reference.startswith("TRV") and booking.deal.amount == Decimal("45000.00")
    assert FollowUp.objects.get(lead=lead, status="cancelled")  # pending follow-up closed with the enquiry
    assert AuditEvent.objects.filter(action="travel.booking_confirmed", target_id=str(lead.pk)).exists()
    assert AuditEvent.objects.filter(action="deal.won", target_id=str(lead.pk)).exists()

    _pay(client, booking.deal, "10000")
    received, pending = balance_of(booking.deal)
    assert received == Decimal("10000.00") and pending == Decimal("35000.00")
    html = client.get(reverse("leads:detail", args=[lead.pk])).content.decode()
    assert "₹45,000.00" in html and "₹10,000.00" in html and "₹35,000.00" in html


# ---------- duplicates ----------


@pytest.mark.django_db
def test_repeat_confirm_creates_one_booking(client, trip):
    lead = _travel_lead(trip)
    client.force_login(trip["sales_a"])
    _confirm(client, lead)
    _confirm(client, lead, reference="SECOND-1")
    assert TravelBooking.objects.count() == 1 and Deal.objects.count() == 1


@pytest.mark.django_db
def test_db_enforces_one_booking_per_deal(trip):
    lead = _travel_lead(trip)
    deal = Deal.objects.create(
        lead=lead,
        customer=lead.customer,
        branch=lead.branch,
        assigned_to=lead.assigned_to,
        closed_by=lead.assigned_to,
        amount=Decimal("1"),
        won_on=TODAY,
    )
    TravelBooking.objects.create(deal=deal, reference="A1", destination="Goa", trip_start=START, trip_end=END)
    with pytest.raises(IntegrityError):
        TravelBooking.objects.create(deal=deal, reference="A2", destination="Goa", trip_start=START, trip_end=END)


@pytest.mark.django_db(transaction=True)
def test_concurrent_confirm_creates_exactly_one_booking(org, travel_pipeline):
    rahul = make_customer("Rahul Race", "+919800000002", org["branch_a"], org["sales_a"])
    t = {**org, "pipeline": travel_pipeline, "rahul": rahul}
    lead = _travel_lead(t)
    barrier = threading.Barrier(2)
    results = []

    def worker(ref):
        close_old_connections()
        try:
            request = RequestFactory().post("/")
            request.user = org["sales_a"]
            barrier.wait()
            booking_services.confirm_booking(
                request,
                leads_for(org["sales_a"]),
                lead.pk,
                amount=Decimal("45000"),
                trip_start=START,
                trip_end=END,
                travellers=4,
                won_on=TODAY,
                reference=ref,
            )
            results.append("booked")
        except AlreadyClosed:
            results.append("already")
        except Exception as exc:  # noqa: BLE001
            results.append(repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(r,)) for r in ("RACE-1", "RACE-2")]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)
    assert sorted(results) == ["already", "booked"], results
    assert TravelBooking.objects.filter(deal__lead=lead).count() == 1
    assert Deal.objects.filter(lead=lead).count() == 1


@pytest.mark.django_db
def test_duplicate_booking_reference_rejected(client, trip):
    first = _travel_lead(trip)
    second = _travel_lead(trip)
    client.force_login(trip["sales_a"])
    _confirm(client, first, reference="GOA-2026-01")
    r = _confirm(client, second, reference="goa-2026-01")
    assert r.status_code == 200 and "already uses this reference" in r.content.decode()
    second.refresh_from_db()
    assert second.status == "open"


# ---------- validation ----------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"trip_end": (START - dt.timedelta(days=1)).isoformat()}, "trip_end"),
        ({"trip_start": (TODAY - dt.timedelta(days=1)).isoformat()}, "trip_start"),
        ({"trip_start": "2026-02-30"}, "trip_start"),
        ({"amount": "0"}, "amount"),
        ({"amount": "-45000"}, "amount"),
        ({"travellers": "0"}, "travellers"),
        ({"won_on": (TODAY + dt.timedelta(days=1)).isoformat()}, "won_on"),
    ],
)
def test_invalid_booking_rejected(client, trip, overrides, field):
    lead = _travel_lead(trip)
    client.force_login(trip["sales_a"])
    r = _confirm(client, lead, **overrides)
    assert r.status_code == 200 and field in r.context["form"].errors
    assert not TravelBooking.objects.exists() and not Deal.objects.exists()


@pytest.mark.django_db
def test_non_travel_enquiry_has_no_booking_page(client, trip, showroom):
    lead = make_lead(trip["rahul"], showroom)
    client.force_login(trip["sales_a"])
    assert client.get(reverse("travel:confirm_booking", args=[lead.pk])).status_code == 404
    travel_lead = _travel_lead(trip)
    r = client.get(reverse("sales:close_won", args=[travel_lead.pk]))
    assert r.status_code == 302 and r.url == reverse("travel:confirm_booking", args=[travel_lead.pk])


# ---------- cancel / complete ----------


@pytest.fixture
def booked(client, trip):
    lead = _travel_lead(trip)
    client.force_login(trip["sales_a"])
    _confirm(client, lead)
    booking = TravelBooking.objects.select_related("deal").get(deal__lead=lead)
    _pay(client, booking.deal, "10000")
    return lead, booking


@pytest.mark.django_db
def test_cancelled_booking_keeps_history_and_payments(client, trip, booked):
    lead, booking = booked
    r = client.post(reverse("travel:cancel_booking", args=[lead.pk]), {"reason": "Flight cancelled"})
    assert r.status_code == 404  # sales staff cannot cancel bookings
    client.force_login(trip["manager_a"])
    client.post(reverse("travel:cancel_booking", args=[lead.pk]), {"reason": "Flight cancelled"})
    booking.refresh_from_db()
    deal = Deal.objects.get(pk=booking.deal_id)
    assert booking.status == "cancelled"
    assert (
        deal.status == "cancelled"
        and deal.cancel_reason == "Flight cancelled"
        and deal.cancelled_by == trip["manager_a"]
    )
    assert Payment.objects.filter(deal=deal, is_void=False).count() == 1  # payment history preserved
    assert balance_of(deal)[0] == Decimal("10000.00")
    lead.refresh_from_db()
    assert lead.status == "won"  # the enquiry history is not rewritten
    assert AuditEvent.objects.filter(action="travel.booking_cancelled").exists()
    assert AuditEvent.objects.filter(action="deal.cancelled").exists()
    # No new payments on a cancelled booking.
    client.force_login(trip["sales_a"])
    _pay(client, deal, "1000")
    assert Payment.objects.filter(deal=deal).count() == 1
    html = client.get(reverse("leads:detail", args=[lead.pk])).content.decode()
    assert "Cancelled" in html and "Flight cancelled" in html and "₹10,000.00" in html


@pytest.mark.django_db
def test_mark_trip_completed(client, trip, booked):
    lead, booking = booked
    client.post(reverse("travel:complete_trip", args=[lead.pk]))
    booking.refresh_from_db()
    lead.refresh_from_db()
    assert booking.status == "completed" and lead.stage.key == "trip_completed"
    client.post(reverse("travel:complete_trip", args=[lead.pk]))  # second time: refused, no change
    assert AuditEvent.objects.filter(action="travel.trip_completed").count() == 1


# ---------- other branch ----------


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["manager_b", "sales_b", "sales_a2"])
def test_other_branch_cannot_access_booking_or_payments(client, trip, booked, role):
    lead, booking = booked
    payment = Payment.objects.get()
    client.force_login(trip[role])
    assert client.get(reverse("leads:detail", args=[lead.pk])).status_code == 404
    assert client.get(reverse("travel:confirm_booking", args=[lead.pk])).status_code == 404
    assert client.post(reverse("travel:complete_trip", args=[lead.pk])).status_code == 404
    assert client.post(reverse("travel:cancel_booking", args=[lead.pk]), {"reason": "x"}).status_code == 404
    assert _pay(client, booking.deal, "500").status_code == 404
    assert client.post(reverse("sales:void_payment", args=[payment.pk]), {"reason": "x"}).status_code == 404
    booking.refresh_from_db()
    assert booking.status == "confirmed" and Payment.objects.count() == 1 and not Payment.objects.get().is_void
