import csv
import datetime as dt
import io
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.reports.csv_export import safe_cell
from apps.sales.models import Deal, Payment
from apps.travel.models import TravelBooking, TravelEnquiry
from conftest import make_customer, make_lead

TODAY = timezone.localdate()


def _deal(lead, amount, *, status="active", won_on=None):
    lead.status = "won"
    lead.stage = lead.pipeline.stages.filter(kind="won").first()
    lead.closed_at = timezone.now()
    lead.save()
    return Deal.objects.create(
        lead=lead,
        customer=lead.customer,
        branch=lead.branch,
        assigned_to=lead.assigned_to,
        closed_by=lead.assigned_to,
        amount=Decimal(amount),
        won_on=won_on or TODAY,
        status=status,
        cancelled_at=timezone.now() if status == "cancelled" else None,
    )


@pytest.fixture
def biz(org, other_pipeline, travel_pipeline):
    a = make_customer("Rahul Verma", "+919876501234", org["branch_a"], org["sales_a"])
    b = make_customer("Vikram Rao", "+919822222222", org["branch_b"], org["sales_b"])
    goa = make_lead(a, travel_pipeline, requirement="Goa")
    TravelEnquiry.objects.create(lead=goa, destination="Goa", travellers=4)
    deal = _deal(goa, "45000")
    TravelBooking.objects.create(
        deal=deal,
        reference="GOA-1",
        destination="Goa",
        trip_start=TODAY + dt.timedelta(days=3),
        trip_end=TODAY + dt.timedelta(days=7),
        travellers=4,
    )
    Payment.objects.create(deal=deal, amount=Decimal("10000"), received_on=TODAY, recorded_by=org["sales_a"])
    phone_b = make_lead(b, other_pipeline, requirement="Galaxy")
    _deal(phone_b, "80000")
    lost = make_lead(a, other_pipeline, requirement="Case")
    lost.status, lost.closed_at = "lost", timezone.now()
    lost.stage = other_pipeline.stages.get(key="lost")
    lost.save()
    make_lead(a, other_pipeline, requirement="Pixel")  # open
    return {**org, "goa": goa, "deal": deal}


@pytest.mark.django_db
def test_owner_dashboard_shows_travel_pending_35000(client, biz):
    client.force_login(biz["owner"])
    r = client.get(reverse("reports:dashboard"))
    s, t = r.context["summary"], r.context["travel"]
    assert s["created"] == 4 and s["won"] == 2 and s["lost"] == 1 and s["win_rate"] == 67
    assert s["sales_value"] == Decimal("125000.00") and s["received"] == Decimal("10000.00")
    assert s["pending"] == Decimal("115000.00")
    assert t["pending_total"] == Decimal("35000.00") and t["pending_count"] == 1
    assert t["confirmed_count"] == 1 and t["upcoming_count"] == 1
    html = r.content.decode()
    assert "₹35,000.00" in html and "Pending on 1 active booking" in html


@pytest.mark.django_db
def test_manager_dashboard_is_branch_scoped(client, biz):
    client.force_login(biz["manager_a"])
    s = client.get(reverse("reports:dashboard")).context["summary"]
    assert s["sales_value"] == Decimal("45000.00") and s["created"] == 3
    client.force_login(biz["manager_b"])
    r = client.get(reverse("reports:dashboard"), {"branch": biz["branch_a"].pk})  # cannot widen
    s = r.context["summary"]
    assert s["sales_value"] == Decimal("80000.00") and r.context["travel"]["pending_total"] == 0


@pytest.mark.django_db
def test_sales_cannot_open_reports_or_exports(client, biz):
    client.force_login(biz["sales_a"])
    for name in ("reports:dashboard", "reports:export_enquiries", "reports:export_sales"):
        assert client.get(reverse(name)).status_code == 403


@pytest.mark.django_db
def test_cancelled_sales_excluded_from_value(client, biz):
    Deal.objects.filter(pk=biz["deal"].pk).update(status="cancelled", cancelled_at=timezone.now())
    client.force_login(biz["owner"])
    s = client.get(reverse("reports:dashboard")).context["summary"]
    assert s["sales_value"] == Decimal("80000.00") and s["pending"] == Decimal("80000.00")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "params",
    [{"date_from": "2026-12-31", "date_to": "2026-01-01"}, {"date_from": "2024-01-01", "date_to": "2026-01-01"}],
)
def test_invalid_or_unbounded_ranges_fall_back(client, biz, params):
    client.force_login(biz["owner"])
    r = client.get(reverse("reports:dashboard"), params)
    assert r.status_code == 200 and r.context["form"].errors
    assert (r.context["end"] - r.context["start"]).days < 366


@pytest.mark.django_db
def test_dashboard_query_count_bounded(client, biz, django_assert_max_num_queries):
    client.force_login(biz["owner"])
    with django_assert_max_num_queries(45):
        client.get(reverse("reports:dashboard"))


# ---------- exports ----------


def _csv(response):
    body = b"".join(response.streaming_content).decode("utf-8").lstrip("﻿")
    return list(csv.reader(io.StringIO(body)))


@pytest.mark.parametrize(
    "value,expected",
    [
        ("=HYPERLINK(1)", "'=HYPERLINK(1)"),
        ("+919876543210", "'+919876543210"),
        ("-2", "'-2"),
        ("@SUM", "'@SUM"),
        ("Rahul", "Rahul"),
        (None, ""),
        (Decimal("45000.00"), "45000.00"),
    ],
)
def test_formula_escaping(value, expected):
    assert safe_cell(value) == expected


@pytest.mark.django_db
def test_export_escapes_formula_and_is_scoped_and_audited(client, biz):
    biz["goa"].customer.__class__.objects.filter(pk=biz["goa"].customer_id).update(name="=cmd|' /C calc'!A0")
    client.force_login(biz["manager_a"])
    rows = _csv(client.get(reverse("reports:export_enquiries")))
    names = [r[2] for r in rows[1:]]
    assert all(n.startswith("'=") for n in names)  # every A-branch enquiry belongs to that customer
    assert "Vikram Rao" not in names  # branch B not exported to manager A
    event = AuditEvent.objects.get(action="export.enquiries")
    assert event.changes["rows"] == [None, 3] and event.actor == biz["manager_a"]
    sales = _csv(client.get(reverse("reports:export_sales")))
    assert len(sales) == 2 and sales[1][5] == "45000.00" and sales[1][6] == "10000.00" and sales[1][7] == "35000.00"
    assert AuditEvent.objects.filter(action="export.sales").exists()


@pytest.mark.django_db
def test_manager_cannot_filter_by_other_branch_staff(client, biz):
    client.force_login(biz["manager_a"])
    r = client.get(reverse("reports:dashboard"), {"staff": biz["sales_b"].pk})
    assert r.context["form"].errors  # not a valid choice → falls back to own scope
    assert r.context["summary"]["sales_value"] == Decimal("45000.00")


@pytest.mark.django_db
def test_export_with_invalid_range_is_refused(client, biz):
    client.force_login(biz["owner"])
    r = client.get(reverse("reports:export_sales"), {"date_from": "2026-12-31", "date_to": "2026-01-01"})
    assert r.status_code == 302 and not AuditEvent.objects.filter(action="export.sales").exists()


@pytest.mark.django_db
def test_range_boundaries_use_local_midnight(client, biz):
    from apps.reports.forms import day_bounds

    lo, hi = day_bounds(TODAY, TODAY)
    assert timezone.localtime(lo).hour == 0 and (hi - lo).days == 1
    Payment.objects.create(
        deal=biz["deal"], amount=Decimal("1"), received_on=TODAY - dt.timedelta(days=1), recorded_by=biz["sales_a"]
    )
    client.force_login(biz["owner"])
    s = client.get(reverse("reports:dashboard"), {"date_from": TODAY.isoformat(), "date_to": TODAY.isoformat()})
    assert s.context["summary"]["received"] == Decimal("10000.00")


@pytest.mark.django_db
def test_by_staff_table_adds_up_to_summary(client, biz):
    client.force_login(biz["owner"])
    ctx = client.get(reverse("reports:dashboard")).context
    assert sum((r["value"] or 0) for r in ctx["by_staff"]) == ctx["summary"]["sales_value"]
    assert all(r["name"] != "—" for r in ctx["by_staff"])


@pytest.mark.parametrize("value", [" =1+1", "＝1+1", "\n=cmd"])
def test_formula_escaping_extra_cases(value):
    assert safe_cell(value).startswith("'")
