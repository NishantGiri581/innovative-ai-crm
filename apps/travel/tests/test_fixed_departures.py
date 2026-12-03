import datetime as dt
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.travel.models import Destination, FixedDeparture, GroupTour, TravelPackage


@pytest.fixture
def departure_package(org):
    destination = Destination.objects.create(name="Goa", country="India", code="GOA")
    package = TravelPackage.objects.create(
        code="GOA-GROUP",
        name="Goa Group Escape",
        destination=destination,
        duration_nights=3,
        duration_days=4,
        selling_price=Decimal("30000.00"),
        currency="INR",
    )
    return package


@pytest.mark.django_db
def test_owner_can_create_fixed_departure(client, org, departure_package):
    client.force_login(org["owner"])
    start = timezone.localdate() + dt.timedelta(days=60)
    response = client.post(
        reverse("travel:departure_create"),
        {
            "code": "GOA-2605",
            "package": departure_package.pk,
            "departure_date": start.isoformat(),
            "return_date": (start + dt.timedelta(days=4)).isoformat(),
            "total_seats": "24",
            "booked_seats": "0",
            "selling_price": "32000.00",
            "currency": "INR",
            "status": "open",
        },
    )
    assert response.status_code == 302
    departure = FixedDeparture.objects.get(code="GOA-2605")
    assert departure.seats_remaining == 24
    assert departure.status == FixedDeparture.Status.OPEN


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["sales_a", "sales_b"])
def test_sales_staff_cannot_create_fixed_departures(client, org, departure_package, who):
    client.force_login(org[who])
    assert client.get(reverse("travel:departure_create")).status_code == 403


@pytest.mark.django_db
def test_manager_can_view_fixed_departures_but_cannot_create(client, org, departure_package):
    departure = FixedDeparture.objects.create(
        code="GOA-MGR",
        package=departure_package,
        departure_date=timezone.localdate() + dt.timedelta(days=60),
        return_date=timezone.localdate() + dt.timedelta(days=64),
        total_seats=20,
        booked_seats=4,
        selling_price=Decimal("30000"),
    )
    client.force_login(org["manager_a"])
    assert client.get(reverse("travel:departure_list")).status_code == 200
    assert departure.seats_remaining == 16
    assert (
        client.post(
            reverse("travel:departure_create"),
            {"code": "DENIED", "package": departure_package.pk},
        ).status_code
        == 403
    )


@pytest.mark.django_db
def test_fixed_departure_dates_and_seats_have_database_guards(departure_package):
    start = timezone.localdate() + dt.timedelta(days=60)
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            FixedDeparture.objects.create(
                code="BAD-DATES",
                package=departure_package,
                departure_date=start,
                return_date=start - dt.timedelta(days=1),
                total_seats=20,
                booked_seats=0,
                selling_price=Decimal("30000"),
            )
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            FixedDeparture.objects.create(
                code="BAD-SEATS",
                package=departure_package,
                departure_date=start,
                return_date=start + dt.timedelta(days=4),
                total_seats=10,
                booked_seats=11,
                selling_price=Decimal("30000"),
            )


@pytest.mark.django_db
def test_duplicate_fixed_departure_code_is_rejected(client, org, departure_package):
    start = timezone.localdate() + dt.timedelta(days=60)
    FixedDeparture.objects.create(
        code="GOA-DUP",
        package=departure_package,
        departure_date=start,
        return_date=start + dt.timedelta(days=4),
        total_seats=20,
        selling_price=Decimal("30000"),
    )
    client.force_login(org["owner"])
    response = client.post(
        reverse("travel:departure_create"),
        {
            "code": "goa-dup",
            "package": departure_package.pk,
            "departure_date": start.isoformat(),
            "return_date": (start + dt.timedelta(days=4)).isoformat(),
            "total_seats": "20",
            "booked_seats": "0",
            "selling_price": "30000.00",
            "currency": "INR",
            "status": "open",
        },
    )
    assert response.status_code == 200
    assert "code" in response.context["form"].errors


@pytest.mark.django_db
def test_owner_can_create_and_complete_group_tour(client, org, departure_package):
    start = timezone.localdate() - dt.timedelta(days=4)
    departure = FixedDeparture.objects.create(
        code="GOA-G1",
        package=departure_package,
        departure_date=start,
        return_date=start + dt.timedelta(days=4),
        total_seats=20,
        selling_price=Decimal("30000"),
    )
    client.force_login(org["owner"])
    response = client.post(
        reverse("travel:group_tour_create"),
        {
            "reference": "GT-GOA-001",
            "fixed_departure": departure.pk,
            "tour_leader": "Amit Sharma",
            "notes": "Airport pickup confirmed manually",
            "status": "planning",
        },
    )
    assert response.status_code == 302
    tour = GroupTour.objects.get(reference="GT-GOA-001")
    assert tour.status == GroupTour.Status.PLANNING
    confirm = client.post(reverse("travel:group_tour_confirm", args=[tour.pk]))
    assert confirm.status_code == 302
    tour.refresh_from_db()
    assert tour.status == GroupTour.Status.CONFIRMED

    complete = client.post(reverse("travel:group_tour_complete", args=[tour.pk]))
    assert complete.status_code == 302
    tour.refresh_from_db()
    assert tour.status == GroupTour.Status.COMPLETED


@pytest.mark.django_db
def test_group_tour_requires_one_fixed_departure(departure_package):
    start = timezone.localdate() + dt.timedelta(days=60)
    first = FixedDeparture.objects.create(
        code="GOA-G2",
        package=departure_package,
        departure_date=start,
        return_date=start + dt.timedelta(days=4),
        total_seats=20,
        selling_price=Decimal("30000"),
    )
    second = FixedDeparture.objects.create(
        code="GOA-G3",
        package=departure_package,
        departure_date=start + dt.timedelta(days=7),
        return_date=start + dt.timedelta(days=11),
        total_seats=20,
        selling_price=Decimal("30000"),
    )
    GroupTour.objects.create(reference="GT-1", fixed_departure=first)
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            GroupTour.objects.create(reference="GT-2", fixed_departure=first)
    assert not GroupTour.objects.filter(fixed_departure=second).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("status", [FixedDeparture.Status.CLOSED, FixedDeparture.Status.CANCELLED])
def test_closed_or_cancelled_departure_has_no_remaining_seats(departure_package, status):
    departure = FixedDeparture.objects.create(
        code=f"STATUS-{status}",
        package=departure_package,
        departure_date=timezone.localdate() + dt.timedelta(days=60),
        return_date=timezone.localdate() + dt.timedelta(days=64),
        total_seats=20,
        booked_seats=8,
        selling_price=Decimal("30000"),
        status=status,
    )
    assert departure.seats_remaining == 0


@pytest.mark.django_db
def test_confirmed_tour_cannot_complete_before_departure_end(client, org, departure_package):
    start = timezone.localdate() + dt.timedelta(days=60)
    departure = FixedDeparture.objects.create(
        code="GOA-BEFORE-END",
        package=departure_package,
        departure_date=start,
        return_date=start + dt.timedelta(days=4),
        total_seats=20,
        selling_price=Decimal("30000"),
    )
    tour = GroupTour.objects.create(
        reference="GT-BEFORE-END",
        fixed_departure=departure,
        status=GroupTour.Status.CONFIRMED,
    )
    client.force_login(org["owner"])

    response = client.post(reverse("travel:group_tour_complete", args=[tour.pk]))

    assert response.status_code == 302
    tour.refresh_from_db()
    assert tour.status == GroupTour.Status.CONFIRMED
