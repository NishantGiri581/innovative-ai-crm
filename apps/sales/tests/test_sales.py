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
from apps.leads.models import Activity, Lead
from apps.leads.selectors import leads_for
from apps.sales import services
from apps.sales.models import Deal, Payment
from apps.sales.money import format_money
from apps.sales.selectors import balance_of, deals_for, with_balance
from conftest import make_customer, make_lead

TODAY = timezone.localdate()


@pytest.fixture
def world(org, other_pipeline):
    c_a = make_customer("Rahul Sharma", "+919876543210", org["branch_a"], org["sales_a"])
    c_b = make_customer("Vikram Rao", "+919822222222", org["branch_b"], org["sales_b"])
    return {
        **org,
        "pipeline": other_pipeline,
        "lead_a": make_lead(c_a, other_pipeline, requirement="iPhone 16", expected_value=Decimal("79900")),
        "lead_b": make_lead(c_b, other_pipeline, requirement="Galaxy S25"),
    }


def _won(client, lead, **overrides):
    data = {"amount": "79900", "won_on": TODAY.isoformat(), "notes": "Paid by card"}
    data.update(overrides)
    return client.post(reverse("sales:close_won", args=[lead.pk]), data)


# ---------- money ----------


@pytest.mark.parametrize(
    "value,expected",
    [
        (Decimal("45000"), "₹45,000.00"),
        (Decimal("35000"), "₹35,000.00"),
        (Decimal("1234567.5"), "₹12,34,567.50"),
        (Decimal("999"), "₹999.00"),
        (Decimal("100000"), "₹1,00,000.00"),
        (Decimal("-500"), "-₹500.00"),
    ],
)
def test_indian_money_format(value, expected):
    assert format_money(value) == expected


# ---------- close won ----------


@pytest.mark.django_db
def test_close_won_creates_deal_atomically(client, world):
    lead = world["lead_a"]
    FollowUp.objects.create(
        lead=lead, branch=lead.branch, assigned_to=lead.assigned_to, created_by=lead.assigned_to, due_at=timezone.now()
    )
    client.force_login(world["sales_a"])
    assert client.get(reverse("sales:close_won", args=[lead.pk])).context["form"].initial["amount"] == Decimal("79900")
    assert _won(client, lead).status_code == 302
    lead.refresh_from_db()
    deal = Deal.objects.get(lead=lead)
    assert lead.status == "won" and lead.stage.key == "won" and lead.closed_at
    assert deal.amount == Decimal("79900.00") and deal.won_on == TODAY and deal.closed_by == world["sales_a"]
    assert deal.branch == world["branch_a"] and deal.assigned_to == world["sales_a"] and deal.customer == lead.customer
    assert AuditEvent.objects.filter(action="deal.won", target_id=str(lead.pk)).exists()
    assert lead.activities.filter(kind=Activity.Kind.WON).exists()
    assert FollowUp.objects.get(lead=lead).status == "cancelled"  # pending follow-up closed with the enquiry


@pytest.mark.django_db
def test_repeat_submit_creates_one_deal(client, world):
    client.force_login(world["sales_a"])
    _won(client, world["lead_a"])
    _won(client, world["lead_a"], amount="1")
    assert Deal.objects.filter(lead=world["lead_a"]).count() == 1
    assert Deal.objects.get(lead=world["lead_a"]).amount == Decimal("79900.00")


@pytest.mark.django_db
def test_db_enforces_one_deal_per_lead(world):
    lead = world["lead_a"]
    kwargs = {
        "lead": lead,
        "customer": lead.customer,
        "branch": lead.branch,
        "assigned_to": lead.assigned_to,
        "closed_by": lead.assigned_to,
        "amount": Decimal("1"),
        "won_on": TODAY,
    }
    Deal.objects.create(**kwargs)
    with pytest.raises(IntegrityError):
        Deal.objects.create(**kwargs)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "overrides",
    [
        {"amount": "0"},
        {"amount": "-10"},
        {"amount": "abc"},
        {"amount": "1000000000000"},
        {"won_on": "2026-02-30"},
        {"won_on": (TODAY.replace(year=TODAY.year + 1)).isoformat()},
    ],
)
def test_invalid_close_won_rejected(client, world, overrides):
    client.force_login(world["sales_a"])
    r = _won(client, world["lead_a"], **overrides)
    assert r.status_code == 200
    assert not Deal.objects.exists()


@pytest.mark.django_db
def test_stale_close_refused(client, world):
    lead = world["lead_a"]
    stale = lead.updated_at.isoformat()
    lead.save()
    client.force_login(world["sales_a"])
    _won(client, lead, lead_version=stale)
    assert not Deal.objects.exists()


@pytest.mark.django_db
def test_closed_lead_cannot_move_stage_or_get_followup(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    _won(client, lead)
    demo = lead.pipeline.stages.get(key="demo")
    client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": demo.pk})
    lead.refresh_from_db()
    assert lead.stage.key == "won"


@pytest.mark.django_db(transaction=True)
def test_concurrent_close_won_creates_exactly_one_deal(org, other_pipeline):
    """Two real database connections close the same enquiry at the same moment."""
    customer = make_customer("Race Test", "+919800000001", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, other_pipeline)
    barrier = threading.Barrier(2)
    results = []

    def worker(amount):
        close_old_connections()
        try:
            request = RequestFactory().post("/")
            request.user = org["sales_a"]
            barrier.wait()
            services.close_won(request, leads_for(org["sales_a"]), lead.pk, amount=Decimal(amount), won_on=TODAY)
            results.append("won")
        except services.AlreadyClosed:
            results.append("already")
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            results.append(repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(a,)) for a in ("100", "200")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results) == ["already", "won"], results
    assert Deal.objects.filter(lead=lead).count() == 1
    assert AuditEvent.objects.filter(action="deal.won", target_id=str(lead.pk)).count() == 1


# ---------- close lost / reopen ----------


@pytest.mark.django_db
def test_close_lost_with_reason_and_reopen(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    client.post(reverse("sales:close_lost", args=[lead.pk]), {"reason": "price", "notes": "Found cheaper online"})
    lead.refresh_from_db()
    assert lead.status == "lost" and lead.stage.key == "lost"
    act = lead.activities.get(kind=Activity.Kind.LOST)
    assert act.data["reason_label"] == "Price too high" and act.body == "Found cheaper online"
    assert client.post(reverse("sales:reopen", args=[lead.pk])).status_code == 404  # sales cannot reopen
    client.force_login(world["manager_a"])
    client.post(reverse("sales:reopen", args=[lead.pk]))
    lead.refresh_from_db()
    assert lead.status == "open" and lead.stage.key == "new" and lead.closed_at is None
    assert AuditEvent.objects.filter(action="lead.reopened").exists()


@pytest.mark.django_db
def test_lost_requires_reason(client, world):
    client.force_login(world["sales_a"])
    client.post(reverse("sales:close_lost", args=[world["lead_a"].pk]), {"reason": ""})
    world["lead_a"].refresh_from_db()
    assert world["lead_a"].status == "open"


@pytest.mark.django_db
def test_won_enquiry_cannot_be_reopened(client, world):
    client.force_login(world["sales_a"])
    _won(client, world["lead_a"])
    client.force_login(world["owner"])
    client.post(reverse("sales:reopen", args=[world["lead_a"].pk]))
    world["lead_a"].refresh_from_db()
    assert world["lead_a"].status == "won"


# ---------- payments ----------


@pytest.fixture
def deal(client, world):
    client.force_login(world["sales_a"])
    _won(client, world["lead_a"])
    return Deal.objects.get(lead=world["lead_a"])


def _pay(client, deal, **overrides):
    data = {
        "amount": "10000",
        "received_on": TODAY.isoformat(),
        "method": "upi",
        "reference": "UPI123",
        "creation_token": str(uuid.uuid4()),
    }
    data.update(overrides)
    return client.post(reverse("sales:add_payment", args=[deal.pk]), data)


@pytest.mark.django_db
def test_payment_and_pending_balance(client, world, deal):
    _pay(client, deal)
    received, pending = balance_of(deal)
    assert received == Decimal("10000.00") and pending == Decimal("69900.00")
    annotated = with_balance(Deal.objects.filter(pk=deal.pk)).get()
    assert annotated.received == received and annotated.pending == pending
    assert AuditEvent.objects.filter(action="payment.recorded").exists()
    html = client.get(reverse("leads:detail", args=[world["lead_a"].pk])).content.decode()
    assert "₹69,900.00" in html and "₹10,000.00" in html


@pytest.mark.django_db
def test_payment_double_submit_is_idempotent(client, world, deal):
    token = str(uuid.uuid4())
    _pay(client, deal, creation_token=token)
    _pay(client, deal, creation_token=token)
    assert Payment.objects.filter(deal=deal).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "overrides",
    [
        {"amount": "0"},
        {"amount": "-1"},
        {"amount": "80000"},  # more than pending
        {"received_on": TODAY.replace(year=TODAY.year + 1).isoformat()},
        {"method": "bitcoin"},
    ],
)
def test_invalid_payments_rejected(client, world, deal, overrides):
    _pay(client, deal, **overrides)
    assert not Payment.objects.exists()


@pytest.mark.django_db
def test_void_payment_keeps_history_and_restores_balance(client, world, deal):
    _pay(client, deal)
    payment = Payment.objects.get()
    assert client.post(reverse("sales:void_payment", args=[payment.pk]), {"reason": "Wrong amount"}).status_code == 404
    client.force_login(world["manager_a"])
    client.post(reverse("sales:void_payment", args=[payment.pk]), {"reason": "Wrong amount"})
    payment.refresh_from_db()
    assert payment.is_void and payment.void_reason == "Wrong amount" and payment.voided_by == world["manager_a"]
    assert balance_of(deal) == (Decimal("0.00"), Decimal("79900.00"))
    assert Payment.objects.count() == 1  # never deleted
    assert AuditEvent.objects.filter(action="payment.voided").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["manager_b", "sales_a2", "sales_b"])
def test_other_branch_cannot_see_or_pay_deal(client, world, deal, role):
    _pay(client, deal)
    payment = Payment.objects.get()
    client.force_login(world[role])
    assert deal not in deals_for(world[role])
    assert _pay(client, deal).status_code == 404
    assert client.post(reverse("sales:void_payment", args=[payment.pk]), {"reason": "x"}).status_code == 404
    assert client.get(reverse("leads:detail", args=[world["lead_a"].pk])).status_code == 404
    assert Payment.objects.count() == 1 and not Payment.objects.get().is_void


@pytest.mark.django_db
def test_lead_detail_query_count_with_deal(client, world, deal, django_assert_max_num_queries):
    for _ in range(5):
        _pay(client, deal, amount="100")
    with django_assert_max_num_queries(30):
        assert client.get(reverse("leads:detail", args=[world["lead_a"].pk])).status_code == 200


@pytest.mark.django_db
def test_other_pipeline_customer_to_sale_flow(client, org, other_pipeline):
    """Existing other_pipeline workflow end to end: customer → enquiry → follow-up contact → sale → payment."""
    client.force_login(org["sales_a"])
    client.post(
        reverse("customers:create"),
        {
            "name": "Anita Desai",
            "phone": "98200 12345",
            "branch": org["branch_a"].pk,
            "creation_token": str(uuid.uuid4()),
        },
    )
    customer = org["sales_a"].assigned_customers.get(name="Anita Desai")
    url = reverse("leads:create") + f"?customer={customer.pk}"
    client.post(
        url,
        {
            "source": "walk_in",
            "requirement": "Pixel 9",
            "branch": org["branch_a"].pk,
            "creation_token": str(uuid.uuid4()),
        },
    )
    lead = Lead.objects.get(customer=customer)
    client.post(reverse("followups:contact", args=[lead.pk]), {"channel": "call", "outcome": "interested"})
    _won(client, lead, amount="64999")
    d = Deal.objects.get(lead=lead)
    _pay(client, d, amount="64999", method="card", reference="")
    assert balance_of(d) == (Decimal("64999.00"), Decimal("0.00"))


# ---------- phase 5 review fixes ----------


@pytest.mark.django_db
def test_merge_moves_deals_to_kept_customer(client, world, deal):
    dup = world["lead_a"].customer
    primary = make_customer("Rahul S Sharma", dup.phone, world["branch_a"], world["sales_a"])
    client.force_login(world["manager_a"])
    client.post(reverse("customers:merge"), {"primary": primary.pk, "duplicate": dup.pk})
    deal.refresh_from_db()
    assert deal.customer == primary and deal.lead.customer == primary
    event = AuditEvent.objects.get(action="customer.merged")
    assert event.changes["moved_sales"] == [None, 1]


@pytest.mark.django_db
def test_manager_corrects_amount_not_below_received(client, world, deal):
    _pay(client, deal, amount="10000")
    assert (
        client.post(reverse("sales:correct_amount", args=[deal.pk]), {"amount": "7990", "reason": "typo"}).status_code
        == 404
    )
    client.force_login(world["manager_a"])
    client.post(reverse("sales:correct_amount", args=[deal.pk]), {"amount": "5000", "reason": "typo"})
    deal.refresh_from_db()
    assert deal.amount == Decimal("79900.00")  # below received → refused
    client.post(reverse("sales:correct_amount", args=[deal.pk]), {"amount": "7990", "reason": "Extra zero typed"})
    deal.refresh_from_db()
    assert deal.amount == Decimal("79900.00")  # 7,990 is still below the ₹10,000 received → refused
    client.post(reverse("sales:correct_amount", args=[deal.pk]), {"amount": "69900", "reason": "Discount agreed"})
    deal.refresh_from_db()
    assert deal.amount == Decimal("69900.00")
    assert balance_of(deal) == (Decimal("10000.00"), Decimal("59900.00"))


@pytest.mark.django_db
def test_amount_correction_audited(client, world, deal):
    client.force_login(world["owner"])
    client.post(reverse("sales:correct_amount", args=[deal.pk]), {"amount": "7990", "reason": "Extra zero typed"})
    deal.refresh_from_db()
    assert deal.amount == Decimal("7990.00")
    event = AuditEvent.objects.get(action="deal.amount_corrected")
    assert event.changes["amount"] == ["79900.00", "7990.00"]


@pytest.mark.django_db
def test_cancel_other_pipeline_sale_keeps_payments(client, world, deal):
    _pay(client, deal, amount="1000")
    assert client.post(reverse("sales:cancel_sale", args=[deal.pk]), {"reason": "Returned"}).status_code == 404
    client.force_login(world["manager_a"])
    client.post(reverse("sales:cancel_sale", args=[deal.pk]), {"reason": "Returned"})
    deal.refresh_from_db()
    assert deal.status == "cancelled" and Payment.objects.filter(deal=deal).count() == 1
    client.force_login(world["manager_b"])
    assert client.post(reverse("sales:cancel_sale", args=[deal.pk]), {"reason": "x"}).status_code == 404


@pytest.mark.django_db
def test_closed_enquiry_edit_rules(client, world, deal):
    lead = world["lead_a"]
    lead.refresh_from_db()
    assert client.get(reverse("leads:update", args=[lead.pk])).status_code == 302  # sales: refused
    html = client.get(reverse("leads:detail", args=[lead.pk])).content.decode()
    assert reverse("leads:update", args=[lead.pk]) not in html
    client.force_login(world["manager_a"])
    assert "expected_value" not in client.get(reverse("leads:update", args=[lead.pk])).context["form"].fields


@pytest.mark.django_db
def test_payment_token_bound_to_deal(client, world, deal):
    token = str(uuid.uuid4())
    _pay(client, deal, creation_token=token)
    other_lead = make_lead(world["lead_a"].customer, world["pipeline"])
    _won(client, other_lead, amount="500")
    other = Deal.objects.get(lead=other_lead)
    r = _pay(client, other, amount="100", creation_token=token)  # reused token on another deal
    assert r.status_code == 302
    assert not Payment.objects.filter(deal=other).exists()


@pytest.mark.django_db
def test_overpayment_message_formatted(client, world, deal):
    r = _pay(client, deal, amount="90000")
    msgs = [str(m) for m in r.wsgi_request._messages]
    assert any("₹79,900.00" in m for m in msgs)
