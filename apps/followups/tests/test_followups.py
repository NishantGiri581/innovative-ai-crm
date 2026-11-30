import datetime as dt
import uuid

import pytest
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from apps.followups.models import FollowUp
from apps.followups.selectors import bucket_counts, day_start, followups_for
from apps.followups.templatetags.followups_tags import due_label
from apps.leads.models import Activity, Lead
from conftest import make_customer, make_lead

FMT = "%Y-%m-%dT%H:%M"


def local_fmt(value):
    return timezone.localtime(value).strftime(FMT)


@pytest.fixture
def world(org, other_pipeline):
    c_a = make_customer("Rahul Sharma", "+919876543210", org["branch_a"], org["sales_a"])
    c_a2 = make_customer("Priya Mehta", "+919811111111", org["branch_a"], org["sales_a2"])
    c_b = make_customer("Vikram Rao", "+919822222222", org["branch_b"], org["sales_b"])
    return {
        **org,
        "pipeline": other_pipeline,
        "lead_a": make_lead(c_a, other_pipeline, requirement="iPhone"),
        "lead_a2": make_lead(c_a2, other_pipeline, requirement="Pixel"),
        "lead_b": make_lead(c_b, other_pipeline, requirement="Galaxy"),
    }


def add_followup(lead, due_at, status="pending", **extra):
    if status != "pending":
        extra.setdefault("completed_at", timezone.now())
    return FollowUp.objects.create(
        lead=lead,
        branch=lead.branch,
        assigned_to=lead.assigned_to,
        created_by=lead.assigned_to,
        due_at=due_at,
        status=status,
        **extra,
    )


# ---------- buckets ----------


@pytest.mark.django_db
def test_buckets_use_local_day_boundaries(world):
    start = day_start()
    leads = [make_lead(world["lead_a"].customer, world["pipeline"]) for _ in range(6)]
    add_followup(leads[0], start - dt.timedelta(minutes=30))  # yesterday 23:30 → overdue
    add_followup(leads[1], start + dt.timedelta(minutes=30))  # today 00:30 → today (even if past)
    add_followup(leads[2], start + dt.timedelta(hours=23, minutes=59))  # today 23:59 → today
    add_followup(leads[3], start + dt.timedelta(days=3))  # upcoming
    add_followup(leads[4], start + dt.timedelta(days=9))  # beyond 7 days → none
    add_followup(leads[5], start - dt.timedelta(days=2), status="done")  # done (completed now)
    counts = bucket_counts(followups_for(world["owner"]))
    assert counts == {"overdue": 1, "today": 2, "upcoming": 1, "done": 1}


@pytest.mark.django_db
def test_due_label():
    start = day_start()
    assert due_label(start - dt.timedelta(days=2, hours=1)).startswith("Overdue · 3 days")
    assert due_label(start + dt.timedelta(hours=11)) == "Today 11:00"
    assert due_label(start + dt.timedelta(days=1, hours=10, minutes=30)) == "Tomorrow 10:30"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role,expected",
    [("owner", {"lead_a", "lead_a2", "lead_b"}), ("manager_a", {"lead_a", "lead_a2"}), ("sales_a", {"lead_a"})],
)
def test_followup_list_scope(client, world, role, expected):
    due = day_start() + dt.timedelta(hours=12)
    for key in ("lead_a", "lead_a2", "lead_b"):
        add_followup(world[key], due)
    client.force_login(world[role])
    page = client.get(reverse("followups:list"), {"tab": "today"}).context["page"]
    assert {k for k in ("lead_a", "lead_a2", "lead_b") if any(f.lead == world[k] for f in page)} == expected


@pytest.mark.django_db
def test_filters_cannot_widen_scope(client, world):
    add_followup(world["lead_b"], day_start() + dt.timedelta(hours=12))
    client.force_login(world["manager_a"])
    page = client.get(
        reverse("followups:list"), {"tab": "today", "branch": world["branch_b"].pk, "assigned": world["sales_b"].pk}
    ).context["page"]
    assert list(page) == []


# ---------- schedule / contact / cancel ----------


def _contact(client, lead, **overrides):
    data = {"channel": "call", "outcome": "connected", "notes": "Wants EMI options", "next_channel": "call"}
    data.update(overrides)
    return client.post(reverse("followups:contact", args=[lead.pk]), data)


@pytest.mark.django_db
def test_schedule_then_reschedule_keeps_one_pending(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    first = timezone.now() + dt.timedelta(days=1)
    client.post(reverse("followups:schedule", args=[lead.pk]), {"due_at": local_fmt(first), "channel": "call"})
    second = timezone.now() + dt.timedelta(days=2)
    client.post(
        reverse("followups:schedule", args=[lead.pk]),
        {"due_at": local_fmt(second), "channel": "whatsapp", "purpose": "Send offer"},
    )
    pending = FollowUp.objects.filter(lead=lead, status="pending")
    assert pending.count() == 1
    f = pending.get()
    assert f.channel == "whatsapp" and f.purpose == "Send offer"
    assert local_fmt(f.due_at) == local_fmt(second)
    sets = lead.activities.filter(kind=Activity.Kind.FOLLOWUP_SET)
    assert sets.count() == 2 and "rescheduled_from" in sets.first().data


@pytest.mark.django_db
def test_record_contact_completes_and_schedules_next(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    old = add_followup(lead, timezone.now() - dt.timedelta(hours=2))
    nxt = timezone.now() + dt.timedelta(days=3)
    response = _contact(client, lead, next_due_at=local_fmt(nxt), pending_id=str(old.pk))
    assert response.status_code == 302
    old.refresh_from_db()
    assert old.status == "done" and old.outcome == "connected" and old.completed_by == world["sales_a"]
    assert old.notes == "Wants EMI options"
    new = FollowUp.objects.get(lead=lead, status="pending")
    assert local_fmt(new.due_at) == local_fmt(nxt)
    contact = lead.activities.get(kind=Activity.Kind.CONTACT)
    assert contact.data["completed_followup"] == old.pk and contact.body == "Wants EMI options"


@pytest.mark.django_db
def test_double_submit_of_contact_does_not_complete_next_followup(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    old = add_followup(lead, timezone.now() - dt.timedelta(hours=2))
    payload = {"next_due_at": local_fmt(timezone.now() + dt.timedelta(days=1)), "pending_id": str(old.pk)}
    _contact(client, lead, **payload)
    _contact(client, lead, **payload)  # second click with the same form
    assert FollowUp.objects.filter(lead=lead, status="done").count() == 1
    assert FollowUp.objects.filter(lead=lead, status="pending").count() == 1
    assert lead.activities.filter(kind=Activity.Kind.CONTACT).count() == 1


@pytest.mark.django_db
def test_double_submit_without_pending_creates_one_followup(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    payload = {"next_due_at": local_fmt(timezone.now() + dt.timedelta(days=1)), "pending_id": "none"}
    _contact(client, lead, **payload)
    _contact(client, lead, **payload)
    assert FollowUp.objects.filter(lead=lead).count() == 1
    assert lead.activities.filter(kind=Activity.Kind.CONTACT).count() == 1


@pytest.mark.django_db
def test_contact_without_next_followup(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    _contact(client, lead, outcome="no_answer", notes="")
    assert not FollowUp.objects.filter(lead=lead).exists()
    lead.refresh_from_db()
    assert lead.activities.filter(kind=Activity.Kind.CONTACT, data__outcome="no_answer").exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "delta",
    [dt.timedelta(hours=-2), dt.timedelta(days=400)],
)
def test_invalid_due_dates_rejected(client, world, delta):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    client.post(
        reverse("followups:schedule", args=[lead.pk]), {"due_at": local_fmt(timezone.now() + delta), "channel": "call"}
    )
    _contact(client, lead, next_due_at=local_fmt(timezone.now() + delta))
    assert not FollowUp.objects.filter(lead=lead).exists()


@pytest.mark.django_db
def test_garbage_date_rejected(client, world):
    client.force_login(world["sales_a"])
    client.post(
        reverse("followups:schedule", args=[world["lead_a"].pk]), {"due_at": "2026-13-45T99:99", "channel": "call"}
    )
    assert not FollowUp.objects.exists()


@pytest.mark.django_db
def test_outcome_required(client, world):
    client.force_login(world["sales_a"])
    _contact(client, world["lead_a"], outcome="")
    assert not world["lead_a"].activities.filter(kind=Activity.Kind.CONTACT).exists()


@pytest.mark.django_db
def test_cancel_followup(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    add_followup(lead, timezone.now() + dt.timedelta(days=1))
    client.post(reverse("followups:cancel", args=[lead.pk]), {"reason": "Customer travelling"})
    f = FollowUp.objects.get(lead=lead)
    assert f.status == "cancelled" and f.notes == "Customer travelling"
    assert lead.activities.filter(kind=Activity.Kind.FOLLOWUP_CANCELLED).exists()


@pytest.mark.django_db
def test_db_allows_only_one_pending_per_lead(world):
    add_followup(world["lead_a"], timezone.now())
    with pytest.raises(IntegrityError):
        add_followup(world["lead_a"], timezone.now() + dt.timedelta(days=1))


@pytest.mark.django_db
@pytest.mark.parametrize("role,key", [("manager_a", "lead_b"), ("sales_a", "lead_a2"), ("manager_b", "lead_a")])
def test_out_of_scope_followup_actions_404(client, world, role, key):
    lead = world[key]
    f = add_followup(lead, timezone.now() + dt.timedelta(days=1))
    client.force_login(world[role])
    due = local_fmt(timezone.now() + dt.timedelta(days=2))
    assert (
        client.post(reverse("followups:schedule", args=[lead.pk]), {"due_at": due, "channel": "call"}).status_code
        == 404
    )
    assert _contact(client, lead, next_due_at=due).status_code == 404
    assert client.post(reverse("followups:cancel", args=[lead.pk])).status_code == 404
    f.refresh_from_db()
    assert f.status == "pending" and local_fmt(f.due_at) != due


@pytest.mark.django_db
def test_closed_enquiry_cannot_get_new_followup(client, world):
    lost = make_lead(world["lead_a"].customer, world["pipeline"], stage_key="lost")
    client.force_login(world["sales_a"])
    due = local_fmt(timezone.now() + dt.timedelta(days=1))
    client.post(reverse("followups:schedule", args=[lost.pk]), {"due_at": due, "channel": "call"})
    _contact(client, lost, next_due_at=due)
    assert not FollowUp.objects.filter(lead=lost).exists()
    _contact(client, lost, outcome="not_interested")  # contact itself may still be logged
    assert lost.activities.filter(kind=Activity.Kind.CONTACT).exists()


@pytest.mark.django_db
def test_reassign_moves_pending_followup(client, world):
    lead = world["lead_a"]
    f = add_followup(lead, timezone.now() + dt.timedelta(days=1))
    done = add_followup(make_lead(lead.customer, world["pipeline"]), timezone.now(), status="done")
    client.force_login(world["manager_a"])
    client.post(
        reverse("leads:reassign", args=[lead.pk]), {"branch": world["branch_a"].pk, "assigned_to": world["sales_a2"].pk}
    )
    f.refresh_from_db()
    assert f.assigned_to == world["sales_a2"]
    done.refresh_from_db()
    assert done.assigned_to == world["sales_a"]  # history unchanged
    client.force_login(world["sales_a2"])
    page = client.get(reverse("followups:list"), {"tab": "upcoming"}).context["page"]
    assert f in page.object_list


# ---------- enquiry creation with next follow-up (incl. travel) ----------


@pytest.mark.django_db
def test_travel_enquiry_with_next_followup(client, org, travel_pipeline):
    rahul = make_customer("Rahul Verma", "+919876501234", org["branch_a"], org["sales_a"])
    client.force_login(org["sales_a"])
    start = timezone.localdate() + dt.timedelta(days=30)
    due = timezone.now() + dt.timedelta(days=1)
    payload = {
        "source": "phone",
        "requirement": "Goa package",
        "creation_token": str(uuid.uuid4()),
        "branch": org["branch_a"].pk,
        "travel-destination": "Goa",
        "travel-travel_start": start.isoformat(),
        "travel-travel_end": (start + dt.timedelta(days=4)).isoformat(),
        "travel-travellers": "4",
        "fu-due_at": local_fmt(due),
        "fu-channel": "whatsapp",
        "fu-purpose": "Share Goa quote",
    }
    url = reverse("leads:create") + f"?customer={rahul.pk}&pipeline={travel_pipeline.pk}"
    assert client.post(url, payload).status_code == 302
    lead = Lead.objects.get(customer=rahul)
    f = FollowUp.objects.get(lead=lead, status="pending")
    assert f.channel == "whatsapp" and f.purpose == "Share Goa quote" and f.assigned_to == org["sales_a"]


@pytest.mark.django_db
def test_enquiry_without_followup_and_bad_followup_date(client, world):
    client.force_login(world["sales_a"])
    customer = world["lead_a"].customer
    url = reverse("leads:create") + f"?customer={customer.pk}"
    base = {"source": "walk_in", "requirement": "Case", "branch": world["branch_a"].pk}
    assert client.post(url, {**base, "creation_token": str(uuid.uuid4())}).status_code == 302
    assert not FollowUp.objects.exists()
    past = local_fmt(timezone.now() - dt.timedelta(days=1))
    r = client.post(url, {**base, "requirement": "Charger", "creation_token": str(uuid.uuid4()), "fu-due_at": past})
    assert r.status_code == 200
    assert not Lead.objects.filter(requirement="Charger").exists()


# ---------- dashboard and query counts ----------


@pytest.mark.django_db
def test_dashboard_counts_are_scoped(client, world):
    start = day_start()
    add_followup(world["lead_a"], start - dt.timedelta(days=1))
    add_followup(world["lead_b"], start - dt.timedelta(days=1))
    add_followup(world["lead_a2"], start + dt.timedelta(hours=15))
    client.force_login(world["sales_a"])
    ctx = client.get(reverse("dashboard")).context
    assert ctx["counts"]["overdue"] == 1 and ctx["counts"]["today"] == 0
    assert [f.lead for f in ctx["overdue"]] == [world["lead_a"]]
    client.force_login(world["owner"])
    assert client.get(reverse("dashboard")).context["counts"]["overdue"] == 2


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["dashboard", "followups:list"])
def test_followup_pages_query_count_bounded(client, world, url, django_assert_max_num_queries):
    start = day_start()
    for i in range(30):
        c = make_customer(f"C{i}", f"+9198000000{i:02d}", world["branch_a"], world["sales_a"])
        add_followup(make_lead(c, world["pipeline"]), start + dt.timedelta(hours=12, minutes=i))
    client.force_login(world["manager_a"])
    with django_assert_max_num_queries(15):
        assert client.get(reverse(url)).status_code == 200


@pytest.mark.django_db
def test_lead_detail_shows_followup_card(client, world):
    add_followup(world["lead_a"], day_start() + dt.timedelta(days=1, hours=11), purpose="Share price")
    client.force_login(world["sales_a"])
    html = client.get(reverse("leads:detail", args=[world["lead_a"].pk])).content.decode()
    assert "Tomorrow 11:00" in html and "Share price" in html and "complete follow-up" in html


# ---------- phase 4 review fixes ----------


@pytest.mark.django_db
def test_reassign_across_branches_moves_followup_history(client, world):
    lead = world["lead_a"]
    done = add_followup(lead, timezone.now() - dt.timedelta(hours=1), status="done", completed_by=world["sales_a"])
    client.force_login(world["owner"])
    client.post(
        reverse("leads:reassign", args=[lead.pk]), {"branch": world["branch_b"].pk, "assigned_to": world["sales_b"].pk}
    )
    done.refresh_from_db()
    assert done.branch == world["branch_b"] and done.assigned_to == world["sales_b"]
    assert done.completed_by == world["sales_a"]  # who did the work is kept
    for old in ("sales_a", "manager_a"):
        client.force_login(world[old])
        assert list(client.get(reverse("followups:list"), {"tab": "done"}).context["page"]) == []
        assert client.get(reverse("dashboard")).context["counts"]["done"] == 0
    for new in ("sales_b", "manager_b"):
        client.force_login(world[new])
        assert done in client.get(reverse("followups:list"), {"tab": "done"}).context["page"].object_list


def _version(lead):
    lead.refresh_from_db()
    return lead.updated_at.isoformat()


@pytest.mark.django_db
def test_stale_reschedule_does_not_overwrite_newer_followup(client, world):
    lead = world["lead_a"]
    stale = _version(lead)
    client.force_login(world["sales_a"])
    friday = timezone.now() + dt.timedelta(days=3)
    _contact(client, lead, next_due_at=local_fmt(friday), lead_version=stale)  # sales creates P2
    client.force_login(world["manager_a"])
    r = client.post(
        reverse("followups:schedule", args=[lead.pk]),
        {"due_at": local_fmt(timezone.now() + dt.timedelta(days=10)), "channel": "visit", "lead_version": stale},
    )
    assert r.status_code == 302
    p2 = FollowUp.objects.get(lead=lead, status="pending")
    assert p2.channel == "call" and local_fmt(p2.due_at) == local_fmt(friday)


@pytest.mark.django_db
def test_stale_cancel_does_not_cancel_newer_followup(client, world):
    lead = world["lead_a"]
    stale = _version(lead)
    client.force_login(world["sales_a"])
    _contact(client, lead, next_due_at=local_fmt(timezone.now() + dt.timedelta(days=2)), lead_version=stale)
    client.post(reverse("followups:cancel", args=[lead.pk]), {"lead_version": stale})
    assert FollowUp.objects.filter(lead=lead, status="pending").count() == 1


@pytest.mark.django_db
def test_double_contact_on_closed_lead_logged_once(client, world):
    lost = make_lead(world["lead_a"].customer, world["pipeline"], stage_key="lost")
    client.force_login(world["sales_a"])
    payload = {"outcome": "not_interested", "pending_id": "none", "lead_version": _version(lost)}
    _contact(client, lost, **payload)
    _contact(client, lost, **payload)
    assert lost.activities.filter(kind=Activity.Kind.CONTACT).count() == 1


@pytest.mark.django_db
def test_timeline_shows_readable_labels(client, world):
    client.force_login(world["sales_a"])
    _contact(client, world["lead_a"], channel="whatsapp", outcome="no_answer")
    html = client.get(reverse("leads:detail", args=[world["lead_a"].pk])).content.decode()
    assert "WhatsApp" in html and "No answer" in html and "Noanswer" not in html


@pytest.mark.django_db
def test_lead_page_has_unique_form_ids(client, world):
    import re

    client.force_login(world["sales_a"])
    html = client.get(reverse("leads:detail", args=[world["lead_a"].pk])).content.decode()
    ids = re.findall(r'\sid="([^"]+)"', html)
    assert len(ids) == len(set(ids))


@pytest.mark.django_db
def test_datetime_with_seconds_accepted(client, world):
    client.force_login(world["sales_a"])
    due = timezone.localtime(timezone.now() + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    client.post(reverse("followups:schedule", args=[world["lead_a"].pk]), {"due_at": due, "channel": "call"})
    assert FollowUp.objects.filter(lead=world["lead_a"], status="pending").exists()


@pytest.mark.django_db
def test_create_page_shows_followup_error_with_other_errors(client, world):
    client.force_login(world["sales_a"])
    url = reverse("leads:create") + f"?customer={world['lead_a'].customer.pk}"
    r = client.post(
        url,
        {
            "source": "",  # invalid enquiry field
            "creation_token": str(uuid.uuid4()),
            "branch": world["branch_a"].pk,
            "fu-due_at": local_fmt(timezone.now() - dt.timedelta(days=1)),
        },
    )
    assert r.context["form"].errors and r.context["followup_form"].errors


def test_day_start_handles_skipped_midnight(settings):
    from django.utils import timezone as tz

    from apps.followups.selectors import day_start as ds

    # America/Santiago skipped 00:00 on 2024-09-08 (clocks jumped to 01:00).
    with tz.override("America/Santiago"):
        noon = tz.make_aware(dt.datetime(2024, 9, 8, 12, 0))
        start = ds(noon)
        assert tz.localtime(start).date() == dt.date(2024, 9, 8)
        assert tz.localtime(start).hour == 1
