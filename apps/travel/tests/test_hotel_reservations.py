import datetime as dt
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.sales.models import Deal
from apps.travel.models import HotelReservation, TravelBooking, TravelEnquiry
from conftest import make_customer, make_lead

TODAY = timezone.localdate()
START = TODAY + dt.timedelta(days=30)
END = START + dt.timedelta(days=5)


@pytest.fixture
def hotel_trip(org, travel_pipeline):
    customer = make_customer("Hotel Guest", "+919800003001", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline, requirement="Goa hotel package")
    TravelEnquiry.objects.create(
        lead=lead,
        destination="Goa",
        travel_start=START,
        travel_end=END,
        travellers=4,
    )
    deal = Deal.objects.create(
        lead=lead,
        customer=customer,
        branch=lead.branch,
        assigned_to=lead.assigned_to,
        closed_by=org["sales_a"],
        amount=Decimal("45000"),
        won_on=TODAY,
    )
    booking = TravelBooking.objects.create(
        deal=deal,
        reference="HOTEL-TRIP-1",
        destination="Goa",
        trip_start=START,
        trip_end=END,
        travellers=4,
    )
    return {**org, "lead": lead, "booking": booking}


def payload(**overrides):
    data = {
        "hotel_name": "Sea View Resort",
        "location": "Calangute, Goa",
        "room_category": "Deluxe sea-view room",
        "rooms": "2",
        "occupants": "4",
        "check_in": START.isoformat(),
        "check_out": (START + dt.timedelta(days=3)).isoformat(),
        "meals": "Breakfast included",
        "reference_number": "SVR-8842",
        "status": "requested",
        "confirmation_basis": "agency_recorded",
    }
    data.update(overrides)
    return data


def add_url(trip):
    return reverse("travel:hotel_add", args=[trip["lead"].pk])


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["owner", "manager_a", "sales_a"])
def test_owner_manager_and_assigned_sales_can_record_manual_reservation(client, hotel_trip, role):
    client.force_login(hotel_trip[role])
    response = client.post(add_url(hotel_trip), payload())
    assert response.status_code == 302
    reservation = HotelReservation.objects.get()
    assert reservation.booking == hotel_trip["booking"]
    assert reservation.hotel_name == "Sea View Resort"
    assert reservation.occupants == 4 and reservation.rooms == 2
    assert reservation.status == HotelReservation.Status.REQUESTED
    assert reservation.confirmation_basis == HotelReservation.ConfirmationBasis.AGENCY_RECORDED
    event = AuditEvent.objects.get(action="travel.hotel_reservation_created")
    assert event.actor == hotel_trip[role] and event.branch == hotel_trip["branch_a"]


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["manager_b", "sales_b", "sales_a2"])
def test_out_of_scope_staff_cannot_view_or_change_hotel_reservations(client, hotel_trip, role):
    reservation = HotelReservation.objects.create(
        booking=hotel_trip["booking"], created_by=hotel_trip["sales_a"], **_model_values()
    )
    client.force_login(hotel_trip[role])
    assert client.get(add_url(hotel_trip)).status_code == 404
    edit_url = reverse("travel:hotel_edit", args=[reservation.pk])
    assert client.get(edit_url).status_code == 404
    assert client.post(edit_url, payload(status="cancelled")).status_code == 404
    reservation.refresh_from_db()
    assert reservation.status == HotelReservation.Status.REQUESTED


def _model_values(**overrides):
    values = {
        "hotel_name": "Sea View Resort",
        "location": "Calangute, Goa",
        "room_category": "Deluxe",
        "rooms": 2,
        "occupants": 4,
        "check_in": START,
        "check_out": START + dt.timedelta(days=3),
        "meals": "Breakfast included",
        "reference_number": "SVR-8842",
    }
    values.update(overrides)
    return values


@pytest.mark.django_db
@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"check_out": START.isoformat()}, "check_out"),
        ({"check_in": (START - dt.timedelta(days=1)).isoformat()}, "check_in"),
        ({"check_out": (END + dt.timedelta(days=1)).isoformat()}, "check_out"),
        ({"occupants": "0"}, "occupants"),
        ({"occupants": "5"}, "occupants"),
        ({"rooms": "5"}, "rooms"),
    ],
)
def test_hotel_date_and_occupancy_validation(client, hotel_trip, overrides, field):
    client.force_login(hotel_trip["sales_a"])
    response = client.post(add_url(hotel_trip), payload(**overrides))
    assert response.status_code == 200
    assert field in response.context["form"].errors
    assert not HotelReservation.objects.exists()


@pytest.mark.django_db
def test_database_enforces_intrinsic_date_and_occupancy_constraints(hotel_trip):
    bad = _model_values(check_out=START, rooms=5, occupants=4)
    with pytest.raises(IntegrityError), transaction.atomic():
        HotelReservation.objects.create(booking=hotel_trip["booking"], created_by=hotel_trip["sales_a"], **bad)


@pytest.mark.django_db
def test_database_rejects_supplier_confirmation_without_evidence(hotel_trip):
    with pytest.raises(IntegrityError), transaction.atomic():
        HotelReservation.objects.create(
            booking=hotel_trip["booking"],
            created_by=hotel_trip["sales_a"],
            status="confirmed",
            confirmation_basis="supplier_confirmed",
            **_model_values(reference_number=""),
        )


@pytest.mark.django_db
def test_supplier_confirmation_is_explicit_and_needs_a_reference(client, hotel_trip):
    client.force_login(hotel_trip["sales_a"])
    response = client.post(
        add_url(hotel_trip),
        payload(status="confirmed", confirmation_basis="supplier_confirmed", reference_number=""),
    )
    assert response.status_code == 200
    assert "reference_number" in response.context["form"].errors
    assert not HotelReservation.objects.exists()

    response = client.post(
        add_url(hotel_trip),
        payload(status="confirmed", confirmation_basis="supplier_confirmed", reference_number="SUP-7788"),
    )
    assert response.status_code == 302
    reservation = HotelReservation.objects.get()
    assert reservation.status == "confirmed"
    assert reservation.confirmation_basis == "supplier_confirmed"


@pytest.mark.django_db
def test_agency_recorded_confirmation_never_claims_supplier_availability(client, hotel_trip):
    client.force_login(hotel_trip["sales_a"])
    client.post(
        add_url(hotel_trip),
        payload(status="confirmed", confirmation_basis="agency_recorded", reference_number="AGENCY-12"),
    )
    html = client.get(reverse("leads:detail", args=[hotel_trip["lead"].pk])).content.decode()
    assert "Hotel itinerary" in html
    assert "Agency recorded — not supplier verified" in html
    assert "Supplier-confirmed availability" not in html


@pytest.mark.django_db
def test_cancellation_preserves_reservation_and_audits_status_history(client, hotel_trip):
    reservation = HotelReservation.objects.create(
        booking=hotel_trip["booking"], created_by=hotel_trip["sales_a"], **_model_values()
    )
    client.force_login(hotel_trip["manager_a"])
    response = client.post(reverse("travel:hotel_edit", args=[reservation.pk]), payload(status="cancelled"))
    assert response.status_code == 302
    reservation.refresh_from_db()
    assert HotelReservation.objects.filter(pk=reservation.pk).exists()
    assert reservation.status == "cancelled"
    event = AuditEvent.objects.get(action="travel.hotel_reservation_updated")
    assert event.changes["status"] == ["requested", "cancelled"]

    # Terminal records remain visible and cannot be rewritten or deleted through the UI.
    response = client.post(reverse("travel:hotel_edit", args=[reservation.pk]), payload(status="confirmed"))
    assert response.status_code == 302
    reservation.refresh_from_db()
    assert reservation.status == "cancelled"
    page = client.get(reverse("leads:detail", args=[hotel_trip["lead"].pk])).content.decode()
    assert "Sea View Resort" in page and "Cancelled" in page


@pytest.mark.django_db
def test_completed_reservation_is_terminal(client, hotel_trip):
    reservation = HotelReservation.objects.create(
        booking=hotel_trip["booking"],
        created_by=hotel_trip["sales_a"],
        status="completed",
        **_model_values(),
    )
    client.force_login(hotel_trip["owner"])
    response = client.post(reverse("travel:hotel_edit", args=[reservation.pk]), payload(status="cancelled"))
    assert response.status_code == 302
    reservation.refresh_from_db()
    assert reservation.status == "completed"
