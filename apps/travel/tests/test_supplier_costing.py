import datetime as dt
from decimal import Decimal

import pytest
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.travel.models import (
    Quotation,
    SupplierCostLine,
    TravelEnquiry,
    TravelSupplier,
)
from conftest import make_customer, make_lead


@pytest.fixture
def costing_quote(org, travel_pipeline):
    customer = make_customer("Costing Customer", "+919900002801", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    quotation = Quotation.objects.create(
        lead=lead,
        version=1,
        currency="INR",
        valid_until=timezone.localdate() + dt.timedelta(days=20),
        subtotal=Decimal("40000.00"),
        discount=Decimal("1000.00"),
        tax=Decimal("7020.00"),
        grand_total=Decimal("46020.00"),
        created_by=org["sales_a"],
    )
    supplier = TravelSupplier.objects.create(
        name="Coastal Stays",
        supplier_type=TravelSupplier.Type.HOTEL,
        city="Goa",
        created_by=org["owner"],
    )
    return {"lead": lead, "quotation": quotation, "supplier": supplier, "org": org}


@pytest.mark.django_db
def test_owner_manages_suppliers_while_manager_can_view(client, costing_quote):
    org = costing_quote["org"]
    client.force_login(org["owner"])
    created = client.post(
        reverse("travel:supplier_create"),
        {
            "name": "Island Transfers",
            "supplier_type": TravelSupplier.Type.TRANSPORT,
            "city": "Goa",
            "contact_name": "",
            "phone": "",
            "email": "",
            "notes": "",
            "is_active": "on",
        },
    )
    assert created.status_code == 302
    assert TravelSupplier.objects.filter(name="Island Transfers").exists()

    client.force_login(org["manager_a"])
    assert client.get(reverse("travel:supplier_list")).status_code == 200
    assert client.get(reverse("travel:supplier_create")).status_code == 403

    client.force_login(org["sales_a"])
    assert client.get(reverse("travel:supplier_list")).status_code == 403


@pytest.mark.django_db
def test_cost_lines_apply_cost_plus_markup_and_invalidate_when_edited(client, costing_quote):
    org = costing_quote["org"]
    quotation = costing_quote["quotation"]
    supplier = costing_quote["supplier"]
    client.force_login(org["sales_a"])

    added = client.post(
        reverse("travel:quotation_cost_add", args=[quotation.pk]),
        {
            "supplier": supplier.pk,
            "category": SupplierCostLine.Category.HOTEL,
            "description": "Three hotel nights",
            "quantity": "3",
            "unit_cost": "10000.00",
        },
    )
    assert added.status_code == 302
    line = SupplierCostLine.objects.get(quotation=quotation)
    assert line.extended_cost == Decimal("30000.00")

    applied = client.post(
        reverse("travel:quotation_apply_costing", args=[quotation.pk]),
        {"markup_percent": "20.00"},
    )
    assert applied.status_code == 302
    quotation.refresh_from_db()
    assert quotation.supplier_cost_total == Decimal("30000.00")
    assert quotation.markup_amount == Decimal("6000.00")
    assert quotation.subtotal == Decimal("36000.00")
    assert quotation.grand_total == Decimal("42020.00")
    assert quotation.costing_applied
    assert AuditEvent.objects.filter(action="travel.quotation_costing_applied").exists()

    line.quantity = Decimal("4.000")
    line.save(update_fields=["quantity", "updated_at"])
    quotation.refresh_from_db()
    assert not quotation.costing_applied

    client.post(
        reverse("travel:quotation_apply_costing", args=[quotation.pk]),
        {"markup_percent": "20.00"},
    )
    quotation.refresh_from_db()
    assert quotation.supplier_cost_total == Decimal("40000.00")
    assert quotation.markup_amount == Decimal("8000.00")
    assert quotation.subtotal == Decimal("48000.00")
    assert quotation.grand_total == Decimal("54020.00")


@pytest.mark.django_db
def test_cost_currency_is_the_quotation_currency_and_shared_costs_are_locked(client, costing_quote):
    org = costing_quote["org"]
    quotation = costing_quote["quotation"]
    supplier = costing_quote["supplier"]
    client.force_login(org["sales_a"])
    added = client.post(
        reverse("travel:quotation_cost_add", args=[quotation.pk]),
        {
            "supplier": supplier.pk,
            "category": SupplierCostLine.Category.HOTEL,
            "description": "Hotel stay",
            "quantity": "2",
            "unit_cost": "5000",
        },
    )
    assert added.status_code == 302
    line = SupplierCostLine.objects.get(quotation=quotation)
    quotation.refresh_from_db()
    costing_page = client.get(reverse("travel:quotation_costing", args=[quotation.pk]))
    assert b"INR" in costing_page.content
    response = client.post(
        reverse("travel:quotation_apply_costing", args=[quotation.pk]),
        {"markup_percent": "0"},
    )
    assert response.status_code == 302
    quotation.refresh_from_db()
    assert quotation.subtotal == Decimal("10000.00")
    assert quotation.grand_total == Decimal("16020.00")

    client.post(
        reverse("travel:quotation_edit", args=[quotation.pk]),
        {
            "currency": "USD",
            "valid_until": quotation.valid_until.isoformat(),
            "subtotal": "10000",
            "discount": "1000",
            "tax": "7020",
            "grand_total": "16020",
            "inclusions": "",
            "exclusions": "",
            "terms": "",
        },
    )
    quotation.refresh_from_db()
    assert quotation.currency == "INR"

    client.post(reverse("travel:quotation_share", args=[quotation.pk]))
    line.description = "Changed after sharing"
    with pytest.raises(ValueError):
        line.save()


@pytest.mark.django_db
def test_costing_rejects_discount_above_calculated_subtotal(client, costing_quote):
    org = costing_quote["org"]
    quotation = costing_quote["quotation"]
    supplier = costing_quote["supplier"]
    quotation.discount = Decimal("39000.00")
    quotation.grand_total = Decimal("8020.00")
    quotation.save(update_fields=["discount", "grand_total", "updated_at"])
    SupplierCostLine.objects.create(
        quotation=quotation,
        supplier=supplier,
        category=SupplierCostLine.Category.HOTEL,
        description="One night",
        quantity=Decimal("1"),
        unit_cost=Decimal("10000"),
        created_by=org["sales_a"],
    )

    client.force_login(org["sales_a"])
    response = client.post(
        reverse("travel:quotation_apply_costing", args=[quotation.pk]),
        {"markup_percent": "0"},
    )
    assert response.status_code == 302
    quotation.refresh_from_db()
    assert quotation.subtotal == Decimal("40000.00")
    assert not quotation.costing_applied


@pytest.mark.django_db
def test_costed_quote_cannot_be_shared_until_costing_is_applied(client, costing_quote):
    org = costing_quote["org"]
    quotation = costing_quote["quotation"]
    SupplierCostLine.objects.create(
        quotation=quotation,
        supplier=costing_quote["supplier"],
        category=SupplierCostLine.Category.HOTEL,
        description="Hotel",
        quantity=Decimal("1"),
        unit_cost=Decimal("10000"),
        created_by=org["sales_a"],
    )
    client.force_login(org["sales_a"])
    response = client.post(reverse("travel:quotation_share", args=[quotation.pk]))
    assert response.status_code == 302
    quotation.refresh_from_db()
    assert quotation.status == Quotation.Status.DRAFT


@pytest.mark.django_db
def test_costed_revision_cannot_change_currency_without_fx(client, costing_quote):
    org = costing_quote["org"]
    quotation = costing_quote["quotation"]
    SupplierCostLine.objects.create(
        quotation=quotation,
        supplier=costing_quote["supplier"],
        category=SupplierCostLine.Category.HOTEL,
        description="Hotel",
        quantity=Decimal("1"),
        unit_cost=Decimal("10000"),
        created_by=org["sales_a"],
    )
    client.force_login(org["sales_a"])
    response = client.post(
        reverse("travel:quotation_new_revision", args=[quotation.lead_id]),
        {
            "currency": "USD",
            "valid_until": (timezone.localdate() + dt.timedelta(days=30)).isoformat(),
        },
    )
    assert response.status_code == 302
    assert Quotation.objects.filter(lead=quotation.lead, version=2).count() == 0


@pytest.mark.django_db
def test_costing_rejects_grand_total_over_supported_decimal_range(client, costing_quote):
    org = costing_quote["org"]
    quotation = costing_quote["quotation"]
    quotation.subtotal = Decimal("9999990000.00")
    quotation.discount = Decimal("0.00")
    quotation.tax = Decimal("999.99")
    quotation.grand_total = Decimal("9999990999.99")
    quotation.save(update_fields=["subtotal", "discount", "tax", "grand_total", "updated_at"])
    SupplierCostLine.objects.create(
        quotation=quotation,
        supplier=costing_quote["supplier"],
        category=SupplierCostLine.Category.HOTEL,
        description="Large manual supplier cost",
        quantity=Decimal("1"),
        unit_cost=Decimal("9999999999.00"),
        created_by=org["sales_a"],
    )
    client.force_login(org["sales_a"])
    client.post(
        reverse("travel:quotation_apply_costing", args=[quotation.pk]),
        {"markup_percent": "0"},
    )
    quotation.refresh_from_db()
    assert quotation.subtotal == Decimal("9999990000.00")
    assert not quotation.costing_applied


@pytest.mark.django_db
def test_supplier_costing_is_branch_scoped(client, costing_quote, org):
    client.force_login(org["sales_b"])
    url = reverse("travel:quotation_costing", args=[costing_quote["quotation"].pk])
    assert client.get(url).status_code == 404
    assert client.post(reverse("travel:quotation_cost_add", args=[costing_quote["quotation"].pk])).status_code == 404
    assert not SupplierCostLine.objects.filter(quotation=costing_quote["quotation"]).exists()


@pytest.mark.django_db
def test_quotation_revision_copies_supplier_cost_snapshot(client, costing_quote):
    org = costing_quote["org"]
    quotation = costing_quote["quotation"]
    supplier = costing_quote["supplier"]
    client.force_login(org["sales_a"])
    SupplierCostLine.objects.create(
        quotation=quotation,
        supplier=supplier,
        category=SupplierCostLine.Category.HOTEL,
        description="Three hotel nights",
        quantity=Decimal("3"),
        unit_cost=Decimal("10000"),
        created_by=org["sales_a"],
    )
    client.post(
        reverse("travel:quotation_apply_costing", args=[quotation.pk]),
        {"markup_percent": "20"},
    )
    client.post(
        reverse("travel:quotation_new_revision", args=[quotation.lead_id]),
        {
            "currency": "INR",
            "valid_until": (timezone.localdate() + dt.timedelta(days=30)).isoformat(),
        },
    )
    revision = Quotation.objects.get(lead=quotation.lead, version=2)
    copied_line = SupplierCostLine.objects.get(quotation=revision)
    assert copied_line.supplier == supplier
    assert copied_line.extended_cost == Decimal("30000.00")
    assert revision.costing_applied
    assert revision.subtotal == Decimal("36000.00")


@pytest.mark.django_db
def test_database_guard_prevents_bulk_cost_changes_after_sharing(client, costing_quote, org):
    quotation = costing_quote["quotation"]
    supplier = costing_quote["supplier"]
    line = SupplierCostLine.objects.create(
        quotation=quotation,
        supplier=supplier,
        category=SupplierCostLine.Category.HOTEL,
        description="Hotel stay",
        quantity=Decimal("2"),
        unit_cost=Decimal("5000"),
        created_by=org["sales_a"],
    )
    client.force_login(org["sales_a"])
    client.post(
        reverse("travel:quotation_apply_costing", args=[quotation.pk]),
        {"markup_percent": "0"},
    )
    quotation.refresh_from_db()
    quotation.status = Quotation.Status.SHARED
    quotation.save(update_fields=["status", "updated_at"])

    with pytest.raises(DatabaseError):
        with transaction.atomic():
            SupplierCostLine.objects.filter(pk=line.pk).update(description="Tampered")


@pytest.mark.django_db
def test_database_rejects_applied_costing_that_does_not_match_lines(costing_quote):
    quotation = costing_quote["quotation"]
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            Quotation.objects.filter(pk=quotation.pk).update(
                supplier_cost_total=Decimal("10000"),
                markup_percent=Decimal("0"),
                markup_amount=Decimal("0"),
                subtotal=Decimal("10000"),
                grand_total=Decimal("16020"),
                costing_applied=True,
            )


@pytest.mark.django_db
def test_database_rejects_nonpositive_supplier_costs(costing_quote, org):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            SupplierCostLine.objects.create(
                quotation=costing_quote["quotation"],
                supplier=costing_quote["supplier"],
                category=SupplierCostLine.Category.HOTEL,
                description="Invalid cost",
                quantity=Decimal("0"),
                unit_cost=Decimal("100"),
                created_by=org["sales_a"],
            )
