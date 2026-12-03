import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.travel.models import Destination, ItineraryDay, ItineraryRevision, ManualTravelService, TravelPackage
from conftest import make_customer, make_lead

pytestmark = pytest.mark.django_db


@pytest.fixture
def enquiry(org, travel_pipeline):
    customer = make_customer("Travel guest", "+919800003020", org["branch_a"], org["sales_a"])
    return make_lead(customer, travel_pipeline)


def flight(**overrides):
    start = timezone.localtime() + dt.timedelta(days=3)
    data = {
        "provider": "Example Airlines",
        "origin": "Mumbai",
        "destination": "Goa",
        "starts_at": start.strftime("%Y-%m-%dT%H:%M"),
        "ends_at": (start + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
        "passengers": "2",
        "status": "requested",
        "confirmation_basis": "manual",
    }
    return data | overrides


def add_url(lead, kind="flight"):
    return reverse("travel:service_add", args=[lead.pk, kind])


@pytest.mark.parametrize("role", ["owner", "manager_a", "sales_a"])
def test_scoped_staff_record_a_flight(client, org, enquiry, role):
    client.force_login(org[role])
    assert client.post(add_url(enquiry), flight()).status_code == 302
    service = ManualTravelService.objects.get()
    assert service.lead == enquiry and service.reference == "" and service.kind == "flight"
    assert AuditEvent.objects.get(action="travel.manual_service_created").actor == org[role]
    detail = client.get(reverse("leads:detail", args=[enquiry.pk]))
    assert b"Example Airlines" in detail.content
    assert b"Live availability is unverified" in detail.content


@pytest.mark.parametrize("role", ["manager_b", "sales_b", "sales_a2"])
def test_other_staff_cannot_add_or_edit(client, org, enquiry, role):
    client.force_login(org["owner"])
    client.post(add_url(enquiry), flight())
    service = ManualTravelService.objects.get()
    client.force_login(org[role])
    assert client.post(add_url(enquiry), flight()).status_code == 404
    assert client.post(reverse("travel:service_edit", args=[service.pk]), flight()).status_code == 404


@pytest.mark.parametrize(
    "overrides,error",
    [
        ({"status": "confirmed", "confirmation_basis": "vendor"}, "reference"),
        ({"status": "requested", "confirmation_basis": "vendor", "reference": "EX-1"}, "confirmation_basis"),
        ({"passengers": "0"}, "passengers"),
        ({"ends_at": "2000-01-01T00:00"}, "ends_at"),
    ],
)
def test_invalid_flight_is_rejected(client, org, enquiry, overrides, error):
    client.force_login(org["sales_a"])
    response = client.post(add_url(enquiry), flight(**overrides))
    assert error in response.context["form"].errors
    assert not ManualTravelService.objects.exists()


def test_stale_edit_and_cancellation_history(client, org, enquiry):
    client.force_login(org["sales_a"])
    client.post(add_url(enquiry), flight())
    service = ManualTravelService.objects.get()
    url = reverse("travel:service_edit", args=[service.pk])
    posted = flight(version=service.updated_at.isoformat())
    assert client.post(url, posted | {"reference": "INTERNAL-1"}).status_code == 302
    stale = client.post(url, posted | {"reference": "STALE"})
    assert stale.status_code == 409
    service.refresh_from_db()
    assert service.reference == "INTERNAL-1"
    response = client.post(
        url,
        posted
        | {
            "version": service.updated_at.isoformat(),
            "status": "cancelled",
            "cancel_reason": "Customer changed plans",
            "reference": service.reference,
        },
    )
    assert response.status_code == 302
    service.refresh_from_db()
    assert service.status == "cancelled" and service.cancel_reason == "Customer changed plans"
    assert AuditEvent.objects.filter(action="travel.manual_service_updated").count() == 2
    assert client.post(url, posted).status_code == 409


def test_transport_requires_type_and_records_driver(client, org, enquiry):
    client.force_login(org["sales_a"])
    url = add_url(enquiry, "transport")
    response = client.post(url, flight(driver="Driver A"))
    assert "transport_type" in response.context["form"].errors
    assert client.post(url, flight(transport_type="pickup", driver="Driver A")).status_code == 302
    assert ManualTravelService.objects.get().driver == "Driver A"


def test_sightseeing_day_cannot_belong_to_another_enquiry(client, org, enquiry):
    client.force_login(org["owner"])
    other = make_lead(enquiry.customer, enquiry.pipeline)
    revision = ItineraryRevision.objects.create(lead=other, version=1, title="Other trip", created_by=org["owner"])
    day = ItineraryDay.objects.create(revision=revision, day_number=1, title="Other day")
    response = client.post(add_url(enquiry, "sightseeing"), {"activity": "Fort visit", "itinerary_day": day.pk})
    assert "itinerary_day" in response.context["form"].errors
    assert not ManualTravelService.objects.exists()


def test_sightseeing_links_a_package_and_own_itinerary_day(client, org, enquiry):
    client.force_login(org["sales_a"])
    revision = ItineraryRevision.objects.create(lead=enquiry, version=1, title="Goa trip", created_by=org["owner"])
    start = timezone.localtime() + dt.timedelta(days=3)
    day = ItineraryDay.objects.create(revision=revision, day_number=1, title="Fort day", date=start.date())
    destination = Destination.objects.create(code="GOA", name="Goa", country="India")
    package = TravelPackage.objects.create(
        code="FORT", name="Fort tour", destination=destination, duration_days=1, duration_nights=0, selling_price=200
    )
    details = flight(
        provider="Local operator",
        starts_at=start.strftime("%Y-%m-%dT%H:%M"),
        ends_at="",
        activity="Fort visit",
        itinerary_day=day.pk,
        package=package.pk,
        status="confirmed",
        confirmation_basis="vendor",
        reference="VENDOR-20",
    )
    url = add_url(enquiry, "sightseeing")
    wrong_day = details | {"starts_at": (start + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")}
    assert "starts_at" in client.post(url, wrong_day).context["form"].errors
    assert client.post(url, details).status_code == 302
    service = ManualTravelService.objects.get()
    assert service.itinerary_day == day and service.package == package
    assert service.reference == "VENDOR-20"
    event = AuditEvent.objects.get(action="travel.manual_service_created")
    assert event.changes["reference"] == "changed"
    assert b"Vendor confirmation recorded by staff" in client.get(reverse("leads:detail", args=[enquiry.pk])).content


def test_confirmed_future_service_cannot_be_completed_or_reshaped(client, org, enquiry):
    client.force_login(org["owner"])
    original = flight(status="confirmed")
    assert client.post(add_url(enquiry), original).status_code == 302
    service = ManualTravelService.objects.get()
    url = reverse("travel:service_edit", args=[service.pk])
    edit = original | {"version": service.updated_at.isoformat()}
    assert "status" in client.post(url, edit | {"status": "completed"}).context["form"].errors
    assert "__all__" in client.post(url, edit | {"origin": "Delhi"}).context["form"].errors
    service.refresh_from_db()
    assert service.status == "confirmed" and service.origin == "Mumbai"
