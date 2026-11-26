"""Phase 8 performance smoke suite.

Runs the load-data generator at small scale and checks, per role, that every main page (including the Tour &
Travel pages) renders with a bounded number of queries on full pages of generated data. A missing
select_related / per-row query shows up here as a query count that grows with the 25 rows on a page.
Timing is not asserted (CI machines vary); capacity is measured with loadtests/ (k6).
"""

from __future__ import annotations

import pytest
from django.core.management import call_command
from django.db.models import Count, Q
from django.urls import reverse

from apps.accounts.models import User
from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.leads.models import Lead
from apps.sales.models import Deal
from apps.travel.models import TravelBooking

PASSWORD = "Load-test-pass-2026"


@pytest.fixture(scope="module")
def load_data(django_db_setup, django_db_blocker):
    from django.test import override_settings

    with django_db_blocker.unblock(), override_settings(CRM_ALLOW_DEMO_SEED=True):
        import os

        os.environ["CRM_LOAD_PASSWORD"] = PASSWORD
        try:
            call_command("generate_load_data", customers=1500, branches=3, sales=9, months=12, seed=7, verbosity=0)
        finally:
            os.environ.pop("CRM_LOAD_PASSWORD", None)
        _fill_followup_pages()
    yield
    with django_db_blocker.unblock():
        call_command("flush", interactive=False, verbosity=0)


def _fill_followup_pages():
    """Make the "today" and "overdue" follow-up pages full (25+ rows) for load.sales001, so a per-row query
    on those pages shows up in the query counts."""
    import datetime as dt

    from django.utils import timezone

    now = timezone.localtime()
    pending = list(
        FollowUp.objects.filter(status="pending", assigned_to__username="load.sales001").values_list("pk", flat=True)
    )
    assert len(pending) >= 60, len(pending)
    today = now.replace(hour=23, minute=0) if now.hour < 23 else now
    FollowUp.objects.filter(pk__in=pending[:30]).update(due_at=today)
    FollowUp.objects.filter(pk__in=pending[30:60]).update(due_at=now - dt.timedelta(days=2))


def users():
    return {
        "owner": User.objects.get(username="load.owner"),
        "manager": User.objects.get(username="load.manager01"),
        "sales": User.objects.get(username="load.sales001"),
    }


@pytest.mark.django_db
def test_generated_data_is_representative(load_data):
    statuses = dict(Lead.objects.values_list("status").annotate(n=Count("id")))
    assert Customer.objects.count() == 1500
    assert statuses["open"] > 50 and statuses["won"] > 20 and statuses["lost"] > 50
    # Every open enquiry has exactly one pending follow-up; closed ones none.
    open_leads = Lead.objects.filter(status="open")
    assert FollowUp.objects.filter(status="pending").count() == open_leads.count()
    assert not FollowUp.objects.filter(status="pending").exclude(lead__status="open").exists()
    # Some overdue backlog and some due later.
    from django.utils import timezone

    now = timezone.now()
    assert FollowUp.objects.filter(status="pending", due_at__lt=now).exists()
    assert FollowUp.objects.filter(status="pending", due_at__gt=now).exists()
    # Every won enquiry has a deal and a booking; some bookings still have a balance to collect.
    assert Deal.objects.count() == statuses["won"] == TravelBooking.objects.count()
    pending = Deal.objects.filter(status="active").annotate(paid=Count("payments", filter=Q(payments__is_void=False)))
    assert pending.filter(paid=1).exists() and pending.filter(paid=2).exists()
    # History is spread over time, not all created "now".
    oldest = Lead.objects.order_by("created_at").first().created_at
    assert (now - oldest).days > 200


@pytest.mark.django_db
def test_generator_refuses_non_empty_database(load_data, settings, monkeypatch):
    from django.core.management.base import CommandError

    settings.CRM_ALLOW_DEMO_SEED = True
    monkeypatch.setenv("CRM_LOAD_PASSWORD", PASSWORD)
    with pytest.raises(CommandError, match="already has customers"):
        call_command("generate_load_data", customers=1, branches=1, sales=1, verbosity=0)


@pytest.mark.django_db
def test_generator_disabled_on_live_settings(settings, monkeypatch):
    from django.core.management.base import CommandError

    settings.DEBUG = False
    settings.CRM_ALLOW_DEMO_SEED = False
    monkeypatch.setenv("CRM_LOAD_PASSWORD", PASSWORD)
    with pytest.raises(CommandError, match="disabled"):
        call_command("generate_load_data", customers=1, branches=1, sales=1, verbosity=0)


# (url name, kwargs builder, query string, roles, max queries, minimum rows on the page — proves the page is full).
# Searches return few rows per salesperson; they render the same rows as the unfiltered lists, which must be full.
PAGES = [
    ("dashboard", None, "", ("owner", "manager", "sales"), 12, 0),
    ("customers:list", None, "", ("owner", "manager", "sales"), 10, 20),
    ("customers:list", None, "q=Sharma", ("owner", "manager", "sales"), 10, 0),
    ("customers:list", None, "q=70000001", ("owner", "manager", "sales"), 10, 0),
    ("leads:list", None, "", ("owner", "manager", "sales"), 12, 20),
    ("leads:list", None, "status=won", ("owner", "manager", "sales"), 12, 20),
    ("leads:list", None, "q=Goa", ("owner", "manager", "sales"), 12, 0),
    ("leads:board", None, "", ("owner", "manager", "sales"), 15, 0),
    ("followups:list", None, "tab=today", ("owner", "manager", "sales"), 12, 20),
    ("followups:list", None, "tab=overdue", ("owner", "manager", "sales"), 12, 20),
    ("reports:dashboard", None, "", ("owner", "manager"), 40, 0),
    ("assistant:home", None, "q=departures", ("owner", "manager", "sales"), 8, 0),
    ("assistant:home", None, "q=balances", ("owner", "manager", "sales"), 8, 0),
    ("assistant:home", None, "q=overdue", ("owner", "manager", "sales"), 8, 0),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "kwargs", "query", "roles", "limit", "min_rows"), PAGES)
def test_page_query_count_bounded_on_generated_data(
    load_data, client, django_assert_max_num_queries, name, kwargs, query, roles, limit, min_rows
):
    people = users()
    url = reverse(name) + (f"?{query}" if query else "")
    for role in roles:
        client.force_login(people[role])
        with django_assert_max_num_queries(limit):
            response = client.get(url)
        assert response.status_code == 200, (role, url)
        if min_rows:
            rows = len(response.context["page"].object_list)
            assert rows >= min_rows, f"{role} {url}: only {rows} rows — page not full, query bound proves little"


def _visible_lead(user, **filters):
    from apps.leads.selectors import leads_for

    return leads_for(user).filter(**filters).order_by("-id").first()


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["owner", "manager", "sales"])
def test_travel_enquiry_detail_query_count_bounded(load_data, client, django_assert_max_num_queries, role):
    user = users()[role]
    client.force_login(user)
    booked = _visible_lead(user, status="won", deal__payments__isnull=False)
    open_quote = _visible_lead(user, status="open", travel__quoted_amount__isnull=False)
    for lead in (booked, open_quote):
        assert lead is not None
        with django_assert_max_num_queries(18):
            assert client.get(reverse("leads:detail", args=[lead.pk])).status_code == 200
    customer = booked.customer
    with django_assert_max_num_queries(16):
        assert client.get(reverse("customers:detail", args=[customer.pk])).status_code == 200


@pytest.mark.django_db
def test_travel_writes_query_count_bounded(load_data, client, django_assert_max_num_queries):
    """The main travel writes (quote → contact + next follow-up → confirm booking → payment) succeed and stay
    within a fixed number of queries on a populated database."""
    import datetime as dt
    import uuid

    from django.utils import timezone

    from apps.sales.models import Payment

    sales = users()["sales"]
    client.force_login(sales)
    lead = _visible_lead(sales, status="open", travel__quoted_amount__isnull=True)
    today = timezone.localdate()

    with django_assert_max_num_queries(25):
        r = client.post(
            reverse("leads:record_quote", args=[lead.pk]),
            {"quoted_amount": "52000", "quote_currency": "INR", "quote_shared_on": today.isoformat()},
        )
    assert r.status_code == 302
    lead.travel.refresh_from_db()
    assert lead.travel.quoted_amount == 52000

    pending = FollowUp.objects.get(lead=lead, status="pending")
    next_due = (timezone.localtime() + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    with django_assert_max_num_queries(25):
        r = client.post(
            reverse("followups:contact", args=[lead.pk]),
            {
                "channel": "call",
                "outcome": "interested",
                "notes": "Shared options",
                "next_due_at": next_due,
                "next_channel": "whatsapp",
                "pending_id": str(pending.pk),
            },
        )
    assert r.status_code == 302
    pending.refresh_from_db()
    assert pending.status == "done" and FollowUp.objects.filter(lead=lead, status="pending").count() == 1

    start = today + dt.timedelta(days=30)
    with django_assert_max_num_queries(25):
        r = client.post(
            reverse("travel:confirm_booking", args=[lead.pk]),
            {
                "reference": f"PERF-{lead.pk}",
                "amount": "52000",
                "trip_start": start.isoformat(),
                "trip_end": (start + dt.timedelta(days=4)).isoformat(),
                "travellers": "2",
                "won_on": today.isoformat(),
            },
        )
    assert r.status_code == 302
    deal = Deal.objects.get(lead=lead)

    before = Payment.objects.filter(deal=deal).count()
    with django_assert_max_num_queries(30):
        r = client.post(
            reverse("sales:add_payment", args=[deal.pk]),
            {
                "amount": "10000",
                "received_on": today.isoformat(),
                "method": "upi",
                "reference": "UPI-PERF",
                "creation_token": str(uuid.uuid4()),
            },
        )
    assert r.status_code == 302
    assert Payment.objects.filter(deal=deal).count() == before + 1
