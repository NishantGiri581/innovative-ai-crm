from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.sales.models import Payment
from apps.travel.models import TravelSupplier
from apps.travel.tests.test_billing import bill as bill
from apps.travel.tests.test_billing import issue
from apps.travel.tests.test_cancellation import cancel, refund_action
from apps.travel.tests.test_hotel_reservations import hotel_trip as hotel_trip

pytestmark = pytest.mark.django_db


@pytest.fixture
def cancelled(client, bill):
    client.force_login(bill["owner"])
    assert issue(client, bill).status_code == 302
    Payment.objects.create(
        deal=bill["booking"].deal,
        amount=Decimal("10000"),
        recorded_by=bill["sales_a"],
        received_on=timezone.localdate(),
    )
    assert cancel(client, bill).status_code == 302
    return bill


@pytest.fixture
def vendor(bill):
    return TravelSupplier.objects.create(name="Synthetic vendor", supplier_type="hotel", created_by=bill["owner"])


def request_as(rf, user):
    request = rf.post("/")
    request.user = user
    return request


def test_credit_note_bounds_replay_and_immutable_void(rf, cancelled):
    from apps.leads.services import LeadActionError
    from apps.travel.finance import post_credit_note, void_entry
    from apps.travel.models import CreditNote, FinanceEntry

    request = request_as(rf, cancelled["owner"])
    pk = cancelled["lead"].pk
    token = uuid4()
    first = post_credit_note(request, pk, taxable_amount=Decimal("6000"), reason="Cancelled trip", token=token)
    assert first.note.total == Decimal("7080")
    assert (
        post_credit_note(
            request,
            pk,
            taxable_amount=Decimal("6000"),
            reason="Cancelled trip",
            token=token,
        ).pk
        == first.pk
    )
    for amount, key in [(Decimal("6100"), token), (Decimal("4000.01"), uuid4()), (Decimal("0.01"), uuid4())]:
        with pytest.raises(LeadActionError):
            post_credit_note(request, pk, taxable_amount=amount, reason="Cancelled trip", token=key)
    with pytest.raises(DatabaseError), transaction.atomic():
        CreditNote.objects.filter(pk=first.note_id).update(number="replaced")
    with pytest.raises(DatabaseError), transaction.atomic():
        FinanceEntry.objects.filter(pk=first.pk).delete()
    for _ in range(2):
        void_entry(request, pk, first.pk, reason="Duplicate document")
    assert FinanceEntry.objects.filter(kind="void", original=first).count() == 1
    assert CreditNote.objects.count() == 1
    assert AuditEvent.objects.filter(action="travel.finance_credit").count() == 1


def test_invoiced_refund_needs_credit_and_reconciles_exactly_once(rf, client, cancelled):
    from apps.leads.services import LeadActionError
    from apps.travel.finance import post_credit_note, reconcile_refund, void_entry
    from apps.travel.models import FinanceEntry, TravelRefund

    request = request_as(rf, cancelled["owner"])
    pk = cancelled["lead"].pk
    today = timezone.localdate()
    refund_action(client, cancelled, "approve")
    assert TravelRefund.objects.get().status == "pending"
    note = post_credit_note(request, pk, taxable_amount=Decimal("6000"), reason="Cancelled booking", token=uuid4())
    refund_action(client, cancelled, "approve")
    assert TravelRefund.objects.get().status == "approved"
    with pytest.raises(LeadActionError):
        void_entry(request, pk, note.pk, reason="Incorrect")
    client.force_login(cancelled["manager_a"])
    for _ in range(2):
        refund_action(client, cancelled, "record_paid", paid_on=today, reference="PAYOUT-2501")
    assert FinanceEntry.objects.filter(kind="refund_paid").count() == 1
    with pytest.raises(LeadActionError):
        reconcile_refund(
            request,
            pk,
            amount=Decimal("7000.01"),
            payout_reference="PAYOUT-2501",
            reference="STATEMENT-42",
            posted_on=today,
        )
    for _ in range(2):
        reconcile_refund(
            request,
            pk,
            amount=Decimal("7000"),
            payout_reference="PAYOUT-2501",
            reference="STATEMENT-42",
            posted_on=today,
        )
    assert FinanceEntry.objects.filter(kind="refund_reconciled").count() == 1


def test_vendor_balances_and_profit_do_not_count_cash_twice(rf, client, bill, vendor):
    from apps.leads.services import LeadActionError
    from apps.travel.finance import position, post_cost, void_entry

    client.force_login(bill["owner"])
    assert issue(client, bill).status_code == 302
    request = request_as(rf, bill["owner"])
    lead = bill["lead"]
    today = timezone.localdate()

    def post(kind, amount, **fields):
        return post_cost(
            request, lead.pk, kind=kind, amount=Decimal(amount), posted_on=today, **({"token": uuid4()} | fields)
        )

    token = uuid4()
    bill_entry = post(
        "vendor_bill", "6000", vendor_id=vendor.pk, reference="BILL-25", due_on=today + timedelta(days=7), token=token
    )
    replay = post(
        "vendor_bill", "6000", vendor_id=vendor.pk, reference="BILL-25", due_on=today + timedelta(days=7), token=token
    )
    assert replay.pk == bill_entry.pk
    advance = post("vendor_advance", "2000", vendor_id=vendor.pk, reference="ADV-25")
    with pytest.raises(LeadActionError):
        post("advance_application", "2000.01", bill_id=bill_entry.pk, advance_id=advance.pk)
    application = post("advance_application", "1500", bill_id=bill_entry.pk, advance_id=advance.pk)
    settlement = post("vendor_settlement", "2500", bill_id=bill_entry.pk, reference="PAY-25")
    with pytest.raises(LeadActionError):
        post("vendor_settlement", "2000.01", bill_id=bill_entry.pk, reference="PAY-26")
    with pytest.raises(LeadActionError):
        post("vendor_advance", "100", vendor_id=vendor.pk, reference="pay-25")
    post("expense", "500", description="Airport parking")
    result = position(lead)
    assert (result["vendor_outstanding"], result["advance_available"], result["profit"]) == (2000, 500, 3500)
    with pytest.raises(LeadActionError):
        void_entry(request, lead.pk, bill_entry.pk, reason="Remove")
    void_entry(request, lead.pk, settlement.pk, reason="Entry duplicated by finance")
    assert position(lead)["vendor_outstanding"] == 4500
    assert position(lead)["profit"] == 3500
    void_entry(request, lead.pk, application.pk, reason="Advance applied to the wrong bill")
    result = position(lead)
    assert (result["vendor_outstanding"], result["advance_available"], result["profit"]) == (6000, 2000, 3500)


def test_credit_rolls_back_number_and_journal_on_audit_failure(rf, cancelled, monkeypatch):
    from apps.travel import finance
    from apps.travel.models import CreditNote, CreditNoteSeries, FinanceEntry

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr(finance, "record_event", fail)
    with pytest.raises(RuntimeError, match="Synthetic audit failure"):
        finance.post_credit_note(
            request_as(rf, cancelled["owner"]),
            cancelled["lead"].pk,
            taxable_amount=Decimal("6000"),
            reason="Cancelled trip",
            token=uuid4(),
        )
    assert not CreditNote.objects.exists()
    assert not CreditNoteSeries.objects.exists()
    assert not FinanceEntry.objects.exists()


def test_credit_note_form_and_print_are_linked_to_the_cancelled_invoice(client, cancelled):
    from apps.travel.models import CreditNote, FinanceEntry

    lead = cancelled["lead"]
    location = reverse("travel:finance", args=[lead.pk])
    page = client.get(location)
    token = page.context["credit_form"]["token"].value()
    response = client.post(
        location, {"action": "credit", "token": token, "taxable_amount": "10000", "reason": "Travel cancelled"}
    )
    assert response.status_code == 302
    note = CreditNote.objects.get()
    printed = reverse("travel:credit_note", args=[lead.pk, note.pk])
    content = client.get(printed)
    assert content.status_code == 200 and note.invoice.number.encode() in content.content
    assert b"CGST credited" in content.content
    assert client.get(location).context["revenue"] == 0
    client.force_login(cancelled["manager_b"])
    assert client.get(printed).status_code == 404
    assert FinanceEntry.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_vendor_settlements_cannot_overpay(rf, bill, vendor):
    from apps.travel.finance import position, post_cost
    from apps.travel.models import FinanceEntry
    from apps.travel.tests.test_booking import _concurrent

    lead = bill["lead"]
    today = timezone.localdate()
    owner = bill["owner"]
    posted = post_cost(
        request_as(rf, owner),
        lead.pk,
        kind="vendor_bill",
        amount=Decimal("1000"),
        vendor_id=vendor.pk,
        posted_on=today,
        due_on=today,
        reference="BILL-RACE",
        token=uuid4(),
    )

    def settle(reference):
        post_cost(
            request_as(rf, owner),
            lead.pk,
            kind="vendor_settlement",
            amount=Decimal("600"),
            bill_id=posted.pk,
            posted_on=today,
            reference=reference,
            token=uuid4(),
        )

    results = _concurrent([lambda: settle("PAY-RACE-1"), lambda: settle("PAY-RACE-2")])
    assert results.count("ok") == 1
    assert any(result.startswith("LeadActionError") for result in results)
    assert FinanceEntry.objects.filter(kind="vendor_settlement").count() == 1
    assert position(lead)["vendor_outstanding"] == 400


@pytest.mark.parametrize(("role", "read_code"), [("manager_a", 200), ("manager_b", 404), ("sales_a", 404)])
def test_finance_pages_are_scoped_and_posting_is_owner_only(client, rf, bill, vendor, role, read_code):
    from apps.leads.services import LeadActionError
    from apps.travel.finance import post_cost

    lead = bill["lead"]
    client.force_login(bill[role])
    location = reverse("travel:finance", args=[lead.pk])
    assert client.get(location).status_code == read_code
    assert client.post(location, {"action": "expense"}).status_code == 404
    with pytest.raises(LeadActionError, match="owner"):
        post_cost(
            request_as(rf, bill[role]),
            lead.pk,
            kind="vendor_bill",
            amount=Decimal("100"),
            posted_on=timezone.localdate(),
            vendor_id=vendor.pk,
            token=uuid4(),
        )
