import datetime as dt
from decimal import Decimal

import pytest
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.travel.models import Quotation, TravelEnquiry
from conftest import make_customer, make_lead


@pytest.fixture
def quote_lead(org, travel_pipeline):
    customer = make_customer("Quotation Customer", "+919900002001", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(
        lead=lead,
        destination="Maldives",
        travel_start=timezone.localdate() + dt.timedelta(days=30),
        travel_end=timezone.localdate() + dt.timedelta(days=35),
        travellers=2,
    )
    return lead


@pytest.mark.django_db
def test_create_draft_quotation_and_reject_bad_totals(client, org, quote_lead):
    client.force_login(org["sales_a"])
    response = client.post(
        reverse("travel:quotation_create", args=[quote_lead.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=15)).isoformat(),
            "subtotal": "50000.00",
            "discount": "5000.00",
            "tax": "8100.00",
            "grand_total": "53100.00",
            "inclusions": "Hotel, breakfast",
            "exclusions": "Flights",
            "terms": "Prices are subject to availability.",
        },
    )
    assert response.status_code == 302
    quotation = Quotation.objects.get(lead=quote_lead)
    assert quotation.version == 1
    assert quotation.status == Quotation.Status.DRAFT
    assert quotation.grand_total == Decimal("53100.00")

    bad = client.post(
        reverse("travel:quotation_create", args=[quote_lead.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=15)).isoformat(),
            "subtotal": "50000.00",
            "discount": "5000.00",
            "tax": "8100.00",
            "grand_total": "99999.00",
            "inclusions": "",
            "exclusions": "",
            "terms": "",
        },
    )
    assert bad.status_code == 200
    assert "grand_total" in bad.context["form"].errors
    assert Quotation.objects.filter(lead=quote_lead).count() == 1


@pytest.mark.django_db
def test_share_accept_and_create_new_immutable_version(client, org, quote_lead):
    client.force_login(org["sales_a"])
    client.post(
        reverse("travel:quotation_create", args=[quote_lead.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=15)).isoformat(),
            "subtotal": "50000",
            "discount": "5000",
            "tax": "8100",
            "grand_total": "53100",
            "inclusions": "",
            "exclusions": "",
            "terms": "",
        },
    )
    first = Quotation.objects.get(lead=quote_lead, version=1)
    share = client.post(reverse("travel:quotation_share", args=[first.pk]))
    assert share.status_code == 302
    first.refresh_from_db()
    assert first.status == Quotation.Status.SHARED

    client.force_login(org["manager_a"])
    accept = client.post(
        reverse("travel:quotation_accept", args=[first.pk]),
        {"approval_name": "Rahul Sharma"},
    )
    assert accept.status_code == 302
    first.refresh_from_db()
    assert first.status == Quotation.Status.ACCEPTED
    assert first.approved_by_name == "Rahul Sharma"
    assert first.approved_at is not None
    assert AuditEvent.objects.filter(action="travel.quotation_accepted").exists()

    first.grand_total = Decimal("60000")
    with pytest.raises(ValueError):
        first.save(update_fields=["grand_total"])

    revised = client.post(
        reverse("travel:quotation_new_revision", args=[quote_lead.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=20)).isoformat(),
        },
    )
    assert revised.status_code == 302
    second = Quotation.objects.get(lead=quote_lead, version=2)
    assert second.status == Quotation.Status.DRAFT
    assert second.grand_total == Decimal("53100.00")
    assert second.pk != first.pk


@pytest.mark.django_db
def test_reject_expire_and_out_of_scope_actions(client, org, quote_lead):
    client.force_login(org["sales_a"])
    client.post(
        reverse("travel:quotation_create", args=[quote_lead.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=15)).isoformat(),
            "subtotal": "10000",
            "discount": "0",
            "tax": "1800",
            "grand_total": "11800",
            "inclusions": "",
            "exclusions": "",
            "terms": "",
        },
    )
    quotation = Quotation.objects.get(lead=quote_lead)
    client.post(reverse("travel:quotation_share", args=[quotation.pk]))
    reject = client.post(
        reverse("travel:quotation_reject", args=[quotation.pk]),
        {"reason": "Budget too high"},
    )
    assert reject.status_code == 302
    quotation.refresh_from_db()
    assert quotation.status == Quotation.Status.REJECTED
    assert quotation.rejection_reason == "Budget too high"

    expired_candidate = Quotation.objects.create(
        lead=quote_lead,
        version=2,
        currency="INR",
        valid_until=timezone.localdate() - dt.timedelta(days=1),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.SHARED,
        created_by=org["sales_a"],
    )
    client.force_login(org["manager_a"])
    expire = client.post(reverse("travel:quotation_expire", args=[expired_candidate.pk]))
    assert expire.status_code == 302

    client.force_login(org["sales_b"])
    assert client.post(reverse("travel:quotation_share", args=[quotation.pk])).status_code == 404


@pytest.mark.django_db
def test_database_constraints_prevent_invalid_versions_and_totals(quote_lead, org):
    quotation = Quotation.objects.create(
        lead=quote_lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("1000"),
        tax=Decimal("1620"),
        grand_total=Decimal("10620"),
        created_by=org["sales_a"],
    )
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Quotation.objects.create(
                lead=quote_lead,
                version=1,
                currency="INR",
                valid_until=timezone.localdate() + dt.timedelta(days=10),
                subtotal=Decimal("10000"),
                discount=Decimal("0"),
                tax=Decimal("0"),
                grand_total=Decimal("10000"),
                created_by=org["sales_a"],
            )
    assert quotation.pk is not None


@pytest.mark.django_db
def test_database_formula_and_discount_constraints(quote_lead, org):
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Quotation.objects.create(
                lead=quote_lead,
                version=1,
                currency="INR",
                valid_until=timezone.localdate() + dt.timedelta(days=10),
                subtotal=Decimal("10000"),
                discount=Decimal("11000"),
                tax=Decimal("0"),
                grand_total=Decimal("-1000"),
                created_by=org["sales_a"],
            )


@pytest.mark.django_db
def test_database_rejects_whitespace_approval_and_rejection_metadata(quote_lead, org):
    base = {
        "lead": quote_lead,
        "currency": "INR",
        "valid_until": timezone.localdate() + dt.timedelta(days=10),
        "subtotal": Decimal("10000"),
        "discount": Decimal("0"),
        "tax": Decimal("1800"),
        "grand_total": Decimal("11800"),
        "created_by": org["sales_a"],
    }
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Quotation.objects.create(
                **base,
                version=1,
                status=Quotation.Status.ACCEPTED,
                approved_by_name="   ",
                approved_at=timezone.now(),
            )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Quotation.objects.create(
                **base,
                version=2,
                status=Quotation.Status.REJECTED,
                rejection_reason="\t",
            )


@pytest.mark.django_db
def test_database_guard_blocks_bulk_edits_and_illegal_transitions(quote_lead, org):
    quotation = Quotation.objects.create(
        lead=quote_lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("1000"),
        tax=Decimal("1620"),
        grand_total=Decimal("10620"),
        created_by=org["sales_a"],
    )
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            Quotation.objects.filter(pk=quotation.pk).update(
                status=Quotation.Status.ACCEPTED,
                approved_by_name="Customer",
                approved_at=timezone.now(),
            )

    Quotation.objects.filter(pk=quotation.pk).update(status=Quotation.Status.SHARED)
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            Quotation.objects.filter(pk=quotation.pk).update(
                tax=Decimal("2000"),
                grand_total=Decimal("11000"),
            )


@pytest.mark.django_db
def test_draft_can_be_edited_and_shared_snapshot_cannot(client, org, quote_lead):
    client.force_login(org["sales_a"])
    create = client.post(
        reverse("travel:quotation_create", args=[quote_lead.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=15)).isoformat(),
            "subtotal": "50000",
            "discount": "5000",
            "tax": "8100",
            "grand_total": "53100",
            "inclusions": "Hotel",
            "exclusions": "Flights",
            "terms": "",
        },
    )
    assert create.status_code == 302
    quotation = Quotation.objects.get(lead=quote_lead)
    response = client.post(
        reverse("travel:quotation_edit", args=[quotation.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=20)).isoformat(),
            "subtotal": "60000",
            "discount": "5000",
            "tax": "9900",
            "grand_total": "64900",
            "inclusions": "Hotel, breakfast",
            "exclusions": "Flights",
            "terms": "",
        },
    )
    assert response.status_code == 302
    quotation.refresh_from_db()
    assert quotation.grand_total == Decimal("64900.00")
    client.post(reverse("travel:quotation_share", args=[quotation.pk]))
    response = client.post(
        reverse("travel:quotation_edit", args=[quotation.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=20)).isoformat(),
            "subtotal": "60000",
            "discount": "5000",
            "tax": "9900",
            "grand_total": "64900",
            "inclusions": "Hotel",
            "exclusions": "Flights",
            "terms": "",
        },
    )
    assert response.status_code == 302
    quotation.refresh_from_db()
    assert quotation.status == Quotation.Status.SHARED
    assert quotation.inclusions == "Hotel, breakfast"


@pytest.mark.django_db
def test_revision_requires_fresh_valid_until(client, org, quote_lead):
    client.force_login(org["sales_a"])
    quotation = Quotation.objects.create(
        lead=quote_lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() - dt.timedelta(days=1),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.DRAFT,
        created_by=org["sales_a"],
    )
    response = client.post(
        reverse("travel:quotation_new_revision", args=[quote_lead.pk]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=20)).isoformat(),
        },
    )
    assert response.status_code == 302
    revision = Quotation.objects.get(lead=quote_lead, version=2)
    assert revision.valid_until == timezone.localdate() + dt.timedelta(days=20)
    assert revision.grand_total == quotation.grand_total


@pytest.mark.django_db
def test_overdue_draft_quotation_can_be_expired(client, org, quote_lead):
    quotation = Quotation.objects.create(
        lead=quote_lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() - dt.timedelta(days=1),
        subtotal=Decimal("10000"),
        discount=Decimal("0"),
        tax=Decimal("1800"),
        grand_total=Decimal("11800"),
        status=Quotation.Status.DRAFT,
        created_by=org["sales_a"],
    )
    client.force_login(org["manager_a"])
    response = client.post(reverse("travel:quotation_expire", args=[quotation.pk]))
    assert response.status_code == 302
    quotation.refresh_from_db()
    assert quotation.status == Quotation.Status.EXPIRED


@pytest.mark.django_db
def test_quotation_pdf_uses_version_snapshot(quote_lead, org):
    from apps.integrations.pdf import quotation_lines

    quotation = Quotation.objects.create(
        lead=quote_lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=10),
        subtotal=Decimal("10000"),
        discount=Decimal("1000"),
        tax=Decimal("1800"),
        grand_total=Decimal("10800"),
        inclusions="Hotel",
        exclusions="Flights",
        terms="Manual terms",
        created_by=org["sales_a"],
    )
    _title, lines = quotation_lines(quote_lead, quotation)
    rendered = "\n".join(lines)
    assert "v1" in rendered
    assert "10800" in rendered
    assert "Hotel" in rendered
    assert "Manual terms" in rendered
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Quotation.objects.create(
                lead=quote_lead,
                version=1,
                currency="INR",
                valid_until=timezone.localdate() + dt.timedelta(days=10),
                subtotal=Decimal("10000"),
                discount=Decimal("1000"),
                tax=Decimal("1800"),
                grand_total=Decimal("99999"),
                created_by=org["sales_a"],
            )
