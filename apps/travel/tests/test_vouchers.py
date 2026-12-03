from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from threading import Barrier

import pytest
from django.db import DatabaseError, connections, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.travel.models import HotelReservation, ItineraryDay, ItineraryRevision, ManualTravelService, TravelSupplier
from apps.travel.tests.test_hotel_reservations import hotel_trip as hotel_trip
from apps.travel.tests.test_hotel_reservations import payload

pytestmark = pytest.mark.django_db


@pytest.fixture
def hotel(client, hotel_trip):
    client.force_login(hotel_trip["sales_a"])
    response = client.post(
        reverse("travel:hotel_add", args=[hotel_trip["lead"].pk]),
        payload(status="confirmed", confirmation_basis="supplier_confirmed"),
    )
    assert response.status_code == 302
    return HotelReservation.objects.get()


def issue_url(record, kind="hotel"):
    return reverse("travel:voucher_reservation", args=[kind, record.pk])


def issue(client, record, kind="hotel", **overrides):
    data = {
        "previous_version": "0",
        "source_version": record.updated_at.isoformat(),
        "cancellation_terms": "Cancel by 18:00 local time, two days before check-in.",
    }
    return client.post(issue_url(record, kind), data | overrides)


@pytest.mark.parametrize("role,expected", [("owner", 200), ("manager_a", 200), ("sales_a", 403)])
def test_sensitive_vendor_information_and_owner_edit(client, org, role, expected):
    client.force_login(org["owner"])
    response = client.post(
        reverse("travel:supplier_create"),
        {
            "name": "Example Air",
            "supplier_type": "airline",
            "phone": "555-0100",
            "gstin": "27ABCDE1234F1Z5",
            "contract_reference": "CONTRACT-42",
            "document_reference": "DOC-42",
            "settlement_terms": "Net 30",
            "is_active": "on",
        },
    )
    assert response.status_code == 302
    vendor = TravelSupplier.objects.get()
    client.force_login(org[role])
    response = client.get(reverse("travel:supplier_detail", args=[vendor.pk]))
    assert response.status_code == expected
    if expected == 200:
        for value in (b"CONTRACT-42", b"DOC-42", b"Net 30", b"27ABCDE1234F1Z5"):
            assert value in response.content
    edit = client.get(reverse("travel:supplier_edit", args=[vendor.pk]))
    assert edit.status_code == (200 if role == "owner" else 403)


def test_voucher_scope_and_confirmed_only(client, hotel_trip, hotel):
    from apps.travel.models import VoucherVersion

    for role in ("manager_b", "sales_b", "sales_a2"):
        client.force_login(hotel_trip[role])
        assert client.get(issue_url(hotel)).status_code == 404
        assert issue(client, hotel).status_code == 404
    client.force_login(hotel_trip["sales_a"])
    hotel.confirmation_basis = HotelReservation.ConfirmationBasis.AGENCY_RECORDED
    hotel.status = HotelReservation.Status.PENDING
    hotel.save()
    assert issue(client, hotel).status_code == 409
    assert not VoucherVersion.objects.exists()


def test_numbering_versioning_and_database_immutability(client, hotel_trip, hotel):
    from apps.travel.models import VoucherVersion

    assert issue(client, hotel).status_code == 302
    first = VoucherVersion.objects.get()
    assert first.version == 1
    assert first.number == f"TV-H-{hotel.pk:06d}"
    assert issue(client, hotel).status_code == 409
    assert issue(client, hotel, previous_version="1").status_code == 302
    assert VoucherVersion.objects.count() == 1
    assert issue(client, hotel, previous_version="1", cancellation_terms="Cancel by noon.").status_code == 302
    second = VoucherVersion.objects.get(version=2)
    assert second.number == first.number
    with pytest.raises(DatabaseError), transaction.atomic():
        VoucherVersion.objects.filter(pk=first.pk).update(snapshot={"changed": True})
    with pytest.raises(DatabaseError), transaction.atomic():
        VoucherVersion.objects.filter(pk=first.pk).delete()
    assert VoucherVersion.objects.get(pk=first.pk).snapshot == first.snapshot


def test_pdf_is_frozen_and_has_itinerary_booking_traveller_supplier_terms(client, hotel_trip, hotel):
    from pypdf import PdfReader

    from apps.travel.models import VoucherVersion

    lead = hotel_trip["lead"]
    itinerary = ItineraryRevision.objects.create(
        lead=lead,
        title="Goa coast",
        version=1,
        created_by=hotel_trip["owner"],
        notes="Private itinerary notes",
    )
    ItineraryDay.objects.create(revision=itinerary, day_number=1, title="Beach arrival", activities="Shuttle")
    itinerary.status = ItineraryRevision.Status.SHARED
    itinerary.save()
    supplier = TravelSupplier.objects.create(
        name=hotel.hotel_name,
        supplier_type="hotel",
        created_by=hotel_trip["owner"],
        service_phone="555-0199",
        settlement_terms="NEVER PRINT THIS",
    )
    hotel.supplier = supplier
    hotel.save()
    assert issue(client, hotel, itinerary=itinerary.pk).status_code == 302
    version = VoucherVersion.objects.get()
    pdf_url = reverse("travel:voucher_pdf", args=[version.pk])
    response = client.get(pdf_url)
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert "no-store" in response["Cache-Control"]
    original = response.content
    content = "\n".join(page.extract_text() for page in PdfReader(BytesIO(original)).pages)
    for value in (
        version.number,
        "HOTEL-TRIP-1",
        "Hotel Guest",
        "Sea View Resort",
        "SVR-8842",
        "Cancel by 18:00",
        "Beach arrival",
        "555-0199",
        "No live availability check",
    ):
        assert value in content
    assert "NEVER PRINT THIS" not in content and "Private itinerary notes" not in content
    hotel.hotel_name = "Renamed hotel"
    hotel.status = HotelReservation.Status.CANCELLED
    hotel.save()
    assert client.get(pdf_url).content == original
    assert b"Cancelled" in client.get(issue_url(hotel)).content
    client.force_login(hotel_trip["manager_b"])
    assert client.get(pdf_url).status_code == 404


def test_agency_recorded_flight_voucher_has_no_supplier_confirmation_claim(client, hotel_trip):
    from pypdf import PdfReader

    from apps.travel.models import VoucherVersion

    start = timezone.now() + timedelta(days=5)
    flight = ManualTravelService.objects.create(
        lead=hotel_trip["lead"],
        created_by=hotel_trip["sales_a"],
        kind="flight",
        status="confirmed",
        provider="Example Airline",
        origin="Mumbai",
        destination="Goa",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        reference="AGENCY-REF",
    )
    client.force_login(hotel_trip["sales_a"])
    assert issue(client, flight, "service").status_code == 302
    voucher = VoucherVersion.objects.get()
    assert voucher.number == f"TV-S-{flight.pk:06d}"
    response = client.get(reverse("travel:voucher_pdf", args=[voucher.pk]))
    text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
    assert "Agency recorded" in text and "supplier confirmation unverified" in text
    assert "Recorded reference" in text and "Mumbai" in text


def test_only_same_enquiry_shared_itineraries_and_correct_supplier_types_are_accepted(client, hotel_trip, hotel):
    from conftest import make_lead

    lead = hotel_trip["lead"]
    another_lead = make_lead(lead.customer, lead.pipeline)
    owner = hotel_trip["owner"]
    draft = ItineraryRevision.objects.create(lead=lead, title="Draft", version=1, created_by=owner)
    other = ItineraryRevision.objects.create(
        lead=another_lead, title="Other itinerary", status="shared", version=1, created_by=owner
    )
    for revision in (draft, other):
        assert "itinerary" in issue(client, hotel, itinerary=revision.pk).context["form"].errors
    supplier = TravelSupplier.objects.create(name="Wrong type", supplier_type="airline", created_by=owner)
    response = client.post(
        reverse("travel:hotel_edit", args=[hotel.pk]),
        payload(status="confirmed", confirmation_basis="supplier_confirmed", supplier=supplier.pk),
    )
    assert "supplier" in response.context["form"].errors


def test_cancelled_booking_blocks_new_issue_and_traveller_list_must_match_count(client, hotel_trip, hotel):
    assert "traveller_names" in issue(client, hotel, traveller_names="First traveller").context["form"].errors
    booking = hotel_trip["booking"]
    booking.status = "cancelled"
    booking.save()
    assert issue(client, hotel).status_code == 409


@pytest.mark.django_db(transaction=True)
def test_concurrent_issue_requests_create_one_number_and_version(hotel_trip):
    from apps.travel.models import VoucherVersion

    hotel = HotelReservation.objects.create(
        booking=hotel_trip["booking"], **payload(status="confirmed", confirmation_basis="supplier_confirmed")
    )
    barrier = Barrier(2, timeout=10)

    def submit():
        try:
            browser = Client()
            browser.force_login(hotel_trip["sales_a"])
            barrier.wait()
            return issue(browser, hotel).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [pool.submit(submit) for _ in range(2)]
        assert sorted([first.result(timeout=20), second.result(timeout=20)]) == [302, 409]
    assert VoucherVersion.objects.get().version == 1


def test_long_pdf_paginates_and_treats_markup_as_text():
    from pypdf import PdfReader

    from apps.travel.voucher_pdf import render_voucher

    activities = [f"Day {day}: Early breakfast <departure & briefing>" for day in range(1, 101)]
    pdf = render_voucher(
        "TV-H-000001",
        1,
        "03 Dec 2026",
        {"sections": [["Trip itinerary", activities], ["Cancellation terms", ["Last line"]]]},
    )
    pages = PdfReader(BytesIO(pdf)).pages
    assert len(pages) >= 3
    assert "<departure & briefing>" in pages[0].extract_text()
    assert "Last line" in pages[-1].extract_text()
    for number, page in enumerate(pages, 1):
        assert f"Page {number}" in page.extract_text()
