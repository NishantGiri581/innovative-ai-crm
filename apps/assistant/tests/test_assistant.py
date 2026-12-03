import datetime as dt
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.assistant import rules
from apps.followups.models import FollowUp
from apps.leads.models import Lead
from apps.sales.models import Deal, Payment
from apps.travel.models import TravelBooking
from conftest import make_customer, make_lead

TODAY = timezone.localdate()


def _fu(lead, due):
    return FollowUp.objects.create(
        lead=lead, branch=lead.branch, assigned_to=lead.assigned_to, created_by=lead.assigned_to, due_at=due
    )


def _booking(lead, amount, paid, start):
    lead.status, lead.closed_at = "won", timezone.now()
    lead.stage = lead.pipeline.stages.get(key="booking_confirmed")
    lead.save()
    deal = Deal.objects.create(
        lead=lead,
        customer=lead.customer,
        branch=lead.branch,
        assigned_to=lead.assigned_to,
        closed_by=lead.assigned_to,
        amount=Decimal(amount),
        won_on=TODAY,
    )
    TravelBooking.objects.create(
        deal=deal,
        reference=f"R{lead.pk}",
        destination="Goa",
        trip_start=start,
        trip_end=start + dt.timedelta(days=3),
        travellers=4,
    )
    if paid:
        Payment.objects.create(deal=deal, amount=Decimal(paid), received_on=TODAY, recorded_by=lead.assigned_to)
    return deal


@pytest.fixture
def data(org, other_pipeline, travel_pipeline):
    a = make_customer("Rahul Verma", "+919876501234", org["branch_a"], org["sales_a"])
    b = make_customer("Vikram Rao", "+919822222222", org["branch_b"], org["sales_b"])
    la = make_lead(a, other_pipeline, requirement="iPhone")
    lb = make_lead(b, other_pipeline, requirement="Galaxy")
    _fu(la, timezone.now() - dt.timedelta(days=2))
    _fu(lb, timezone.now() - dt.timedelta(days=2))
    stale = make_lead(a, other_pipeline, requirement="Old")
    Lead.objects.filter(pk=stale.pk).update(last_activity_at=timezone.now() - dt.timedelta(days=10))
    trip_a = make_lead(a, travel_pipeline)
    _booking(trip_a, "45000", "10000", TODAY + dt.timedelta(days=3))
    trip_b = make_lead(b, travel_pipeline)
    _booking(trip_b, "60000", None, TODAY + dt.timedelta(days=20))
    paid = make_lead(a, travel_pipeline)
    _booking(paid, "30000", "30000", TODAY + dt.timedelta(days=5))
    return {**org, "la": la, "lb": lb, "stale": stale, "trip_a": trip_a, "trip_b": trip_b}


def _ask(client, **params):
    return client.get(reverse("assistant:home"), params).context["result"]


@pytest.mark.django_db
def test_overdue_is_scoped(client, data):
    client.force_login(data["sales_a"])
    r = _ask(client, q="overdue")
    assert r.count == 1 and r.rows[0]["label"] == "Rahul Verma"
    client.force_login(data["owner"])
    assert _ask(client, q="overdue").count == 2


@pytest.mark.django_db
def test_no_activity_this_week(client, data):
    client.force_login(data["manager_a"])
    r = _ask(client, q="stale")
    assert r.count == 1 and "Old" in r.rows[0]["detail"]


@pytest.mark.django_db
def test_trips_departing_this_week(client, data):
    client.force_login(data["owner"])
    r = _ask(client, ask="Which trips depart this week?")
    assert r.title == "Trips departing this week"
    assert r.count == 2  # 3 and 5 days out; the 20-day trip is excluded
    assert all(row["url"].startswith("/enquiries/") for row in r.rows)


@pytest.mark.django_db
def test_active_bookings_with_pending_balance(client, data):
    client.force_login(data["owner"])
    r = _ask(client, ask="Which active bookings have a pending balance?")
    assert r.count == 2  # fully paid booking excluded
    assert any("pending ₹35,000.00" in row["when"] for row in r.rows)
    client.force_login(data["manager_a"])
    r = _ask(client, q="balances")
    assert r.count == 1 and "₹35,000.00" in r.rows[0]["when"]


@pytest.mark.django_db
def test_cancelled_booking_not_listed(client, data):
    Deal.objects.filter(lead=data["trip_a"]).update(status="cancelled", cancelled_at=timezone.now())
    TravelBooking.objects.filter(deal__lead=data["trip_a"]).update(status="cancelled")
    client.force_login(data["manager_a"])
    assert _ask(client, q="balances").count == 0
    assert _ask(client, q="departures").count == 1


@pytest.mark.django_db
def test_next_actions_are_personal(client, data):
    client.force_login(data["sales_a"])
    r = _ask(client, q="next")
    labels = [row["detail"] for row in r.rows]
    assert r.count == 2  # overdue follow-up + the stale enquiry without a follow-up
    assert any("no follow-up scheduled" in d for d in labels)


@pytest.mark.parametrize(
    "text,key",
    [
        ("Which follow-ups are overdue?", "overdue"),
        ("show missed calls", "overdue"),
        ("leads with no activity this week", "stale"),
        ("what are my next actions", "next"),
        ("trips departing", "departures"),
        ("unpaid bookings", "balances"),
        ("what is the weather", None),
    ],
)
def test_keyword_matching(text, key):
    assert rules.match(text) == key


@pytest.mark.django_db
def test_unknown_question_and_label(client, data):
    client.force_login(data["sales_a"])
    r = client.get(reverse("assistant:home"), {"ask": "tell me a joke"})
    html = r.content.decode()
    assert r.context["not_understood"] and "Rule-based" in html and "no AI model" in html


@pytest.mark.django_db
def test_assistant_is_read_only(client, data):
    client.force_login(data["owner"])
    assert client.post(reverse("assistant:home"), {"q": "overdue"}).status_code == 405
    before = (Lead.objects.count(), FollowUp.objects.count(), Payment.objects.count())
    client.get(reverse("assistant:home"), {"q": "next"})
    assert (Lead.objects.count(), FollowUp.objects.count(), Payment.objects.count()) == before


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["overdue", "stale", "next", "unplanned", "departures", "balances"])
def test_each_answer_query_count_bounded(client, data, key, django_assert_max_num_queries):
    client.force_login(data["owner"])
    with django_assert_max_num_queries(12):
        client.get(reverse("assistant:home"), {"q": key})


@pytest.mark.parametrize(
    "text,key",
    [
        ("trips this week", "departures"),
        ("overdue payments", "balances"),
        ("download the template", None),
        ("which leads are stale", "stale"),
    ],
)
def test_keyword_matching_prefers_subject_nouns(text, key):
    assert rules.match(text) == key


@pytest.mark.django_db
def test_assistant_rejects_post(client, data):
    client.force_login(data["owner"])
    assert client.post(reverse("assistant:home"), {"q": "overdue"}).status_code == 405


@pytest.mark.django_db
def test_departures_and_unplanned_are_scoped(client, data):
    client.force_login(data["manager_b"])
    r = _ask(client, q="departures")
    assert r.count == 0  # branch B's booking departs in 20 days; A's are not visible
    r = _ask(client, q="unplanned")
    assert all(row["label"] == "Vikram Rao" for row in r.rows)
