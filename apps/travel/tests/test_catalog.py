import uuid
from decimal import Decimal

import pytest
from django.db import IntegrityError
from django.urls import reverse

from apps.leads.models import Lead
from apps.travel.models import Destination, TravelEnquiry, TravelPackage
from conftest import make_customer, make_lead


@pytest.fixture
def catalog(org):
    destination = Destination.objects.create(
        name="Goa",
        country="India",
        state="Goa",
        code="GOI",
    )
    package = TravelPackage.objects.create(
        code="GOA-3N",
        name="Goa Leisure 3 Nights",
        destination=destination,
        duration_nights=3,
        duration_days=4,
        selling_price=Decimal("24999.00"),
        currency="INR",
        inclusions="Hotel, breakfast, airport transfer",
        exclusions="Flights, personal expenses",
        is_active=True,
    )
    return {"org": org, "destination": destination, "package": package}


@pytest.mark.django_db
def test_owner_can_create_destination_and_package(client, catalog):
    org = catalog["org"]
    client.force_login(org["owner"])

    destination_response = client.post(
        reverse("travel:destination_create"),
        {
            "name": "Dubai",
            "country": "United Arab Emirates",
            "state": "Dubai",
            "code": "DXB",
            "is_active": "on",
        },
    )
    assert destination_response.status_code == 302

    destination = Destination.objects.get(code="DXB")
    package_response = client.post(
        reverse("travel:package_create"),
        {
            "code": "DXB-4N",
            "name": "Dubai City 4 Nights",
            "destination": destination.pk,
            "duration_nights": "4",
            "duration_days": "5",
            "selling_price": "89999.00",
            "currency": "INR",
            "inclusions": "Hotel and transfers",
            "exclusions": "Visa and flights",
            "is_active": "on",
        },
    )
    assert package_response.status_code == 302
    assert TravelPackage.objects.filter(code="DXB-4N", destination=destination).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["sales_a", "sales_b"])
def test_sales_staff_cannot_manage_catalog(client, catalog, who):
    org = catalog["org"]
    client.force_login(org[who])

    assert client.get(reverse("travel:destination_list")).status_code == 403
    assert client.get(reverse("travel:package_list")).status_code == 403


@pytest.mark.django_db
def test_duplicate_destination_code_is_rejected_at_database_and_form(client, catalog):
    org = catalog["org"]
    client.force_login(org["owner"])

    response = client.post(
        reverse("travel:destination_create"),
        {
            "name": "Goa International",
            "country": "India",
            "state": "Goa",
            "code": "goi",
            "is_active": "on",
        },
    )
    assert response.status_code == 200
    assert "code" in response.context["form"].errors

    with pytest.raises(IntegrityError):
        Destination.objects.create(name="Another Goa", country="India", code="GOI")


@pytest.mark.django_db
def test_duplicate_package_code_is_rejected_at_database_and_form(client, catalog):
    org = catalog["org"]
    client.force_login(org["owner"])

    response = client.post(
        reverse("travel:package_create"),
        {
            "code": "goa-3n",
            "name": "Duplicate package",
            "destination": catalog["destination"].pk,
            "duration_nights": "3",
            "duration_days": "4",
            "selling_price": "20000.00",
            "currency": "INR",
            "inclusions": "",
            "exclusions": "",
        },
    )
    assert response.status_code == 200
    assert "code" in response.context["form"].errors

    with pytest.raises(IntegrityError):
        TravelPackage.objects.create(
            code="GOA-3N",
            name="Duplicate",
            destination=catalog["destination"],
            duration_nights=3,
            duration_days=4,
            selling_price=Decimal("20000"),
        )


@pytest.mark.django_db
def test_enquiry_can_link_to_active_catalog_package(client, catalog, travel_pipeline):
    org = catalog["org"]
    customer = make_customer("Catalog Customer", "+919900000055", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)

    TravelEnquiry.objects.create(
        lead=lead,
        destination="Goa",
        travellers=2,
        package=catalog["package"],
    )

    assert lead.travel.package == catalog["package"]
    assert catalog["package"].selling_price == Decimal("24999.00")


@pytest.mark.django_db
def test_active_package_catalog_is_scope_independent_for_owner(client, catalog):
    org = catalog["org"]
    client.force_login(org["owner"])
    catalog["package"].is_active = False
    catalog["package"].save(update_fields=["is_active"])

    response = client.get(reverse("travel:package_list"))
    assert response.status_code == 200
    assert b"Goa Leisure 3 Nights" not in response.content


@pytest.mark.django_db
def test_travel_enquiry_create_can_select_active_package(client, catalog, travel_pipeline):
    org = catalog["org"]
    customer = make_customer("Package Customer", "+919900000056", org["branch_a"], org["sales_a"])
    client.force_login(org["sales_a"])
    creation_token = str(uuid.uuid4())
    response = client.post(
        reverse("leads:create") + f"?customer={customer.pk}&pipeline={travel_pipeline.pk}",
        {
            "source": "walk_in",
            "requirement": "Goa family trip",
            "creation_token": creation_token,
            "branch": org["branch_a"].pk,
            "travel-destination": "Goa",
            "travel-package": catalog["package"].pk,
            "travel-travellers": "2",
        },
    )
    assert response.status_code == 302
    lead = Lead.objects.get(customer=customer)
    assert lead.travel.package == catalog["package"]

    page = client.get(reverse("leads:detail", args=[lead.pk]))
    assert b"GOA-3N" in page.content
    assert b"Goa Leisure 3 Nights" in page.content
