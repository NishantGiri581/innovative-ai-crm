import datetime as dt

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.travel.models import ItineraryDay, ItineraryRevision, TravelEnquiry
from conftest import make_customer, make_lead


@pytest.fixture
def itinerary_lead(org, travel_pipeline):
    customer = make_customer("Itinerary Customer", "+919900001001", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(
        lead=lead,
        destination="Goa",
        travel_start=dt.date.today() + dt.timedelta(days=30),
        travel_end=dt.date.today() + dt.timedelta(days=34),
        travellers=2,
    )
    return lead


@pytest.mark.django_db
def test_create_draft_revision_and_day(client, org, itinerary_lead):
    client.force_login(org["sales_a"])
    response = client.post(
        reverse("travel:itinerary_create", args=[itinerary_lead.pk]),
        {"title": "Goa family itinerary", "notes": "Family-friendly route"},
    )
    assert response.status_code == 302
    revision = ItineraryRevision.objects.get(lead=itinerary_lead)
    assert revision.version == 1
    assert revision.status == ItineraryRevision.Status.DRAFT

    day_response = client.post(
        reverse("travel:itinerary_day_save", args=[revision.pk]),
        {
            "day_number": "1",
            "date": (itinerary_lead.travel.travel_start).isoformat(),
            "title": "Arrival and beach",
            "destination": "North Goa",
            "activities": "Airport pickup, Baga beach",
            "hotel": "Goa resort",
            "meals": "Breakfast, dinner",
            "transfer": "Airport transfer",
            "notes": "Keep evening free",
        },
    )
    assert day_response.status_code == 302
    day = revision.days.get(day_number=1)
    assert day.destination == "North Goa"
    assert AuditEvent.objects.filter(action="travel.itinerary_created").exists()


@pytest.mark.django_db
def test_share_locks_draft_and_create_revision_copies_days(client, org, itinerary_lead):
    client.force_login(org["sales_a"])
    first = client.post(
        reverse("travel:itinerary_create", args=[itinerary_lead.pk]),
        {"title": "Version one"},
    )
    assert first.status_code == 302
    revision = ItineraryRevision.objects.get(lead=itinerary_lead)
    ItineraryDay.objects.create(
        revision=revision,
        day_number=1,
        date=itinerary_lead.travel.travel_start,
        title="Arrival",
        destination="Goa",
    )

    shared = client.post(reverse("travel:itinerary_share", args=[revision.pk]))
    assert shared.status_code == 302
    revision.refresh_from_db()
    assert revision.status == ItineraryRevision.Status.SHARED
    assert revision.shared_at is not None

    edit = client.post(
        reverse("travel:itinerary_day_save", args=[revision.pk]),
        {"day_number": "1", "title": "Changed locked day", "destination": "Goa"},
    )
    assert edit.status_code == 302
    assert revision.days.get(day_number=1).title == "Arrival"

    create = client.post(
        reverse("travel:itinerary_new_revision", args=[itinerary_lead.pk]),
        {},
    )
    assert create.status_code == 302
    second = ItineraryRevision.objects.get(lead=itinerary_lead, version=2)
    assert second.status == ItineraryRevision.Status.DRAFT
    assert second.days.get(day_number=1).title == "Arrival"
    assert second.pk != revision.pk


@pytest.mark.django_db
def test_only_sales_with_scope_can_create_itinerary(client, org, itinerary_lead):
    client.force_login(org["sales_b"])
    response = client.post(
        reverse("travel:itinerary_create", args=[itinerary_lead.pk]),
        {"title": "Unauthorized"},
    )
    assert response.status_code == 404
    assert not ItineraryRevision.objects.filter(lead=itinerary_lead).exists()


@pytest.mark.django_db
def test_day_sequence_is_unique_and_dates_are_in_trip_range(client, org, itinerary_lead):
    client.force_login(org["sales_a"])
    revision = ItineraryRevision.objects.create(
        lead=itinerary_lead,
        version=1,
        title="Draft",
        created_by=org["sales_a"],
    )
    ItineraryDay.objects.create(
        revision=revision,
        day_number=1,
        date=itinerary_lead.travel.travel_start,
        title="Day one",
    )
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            ItineraryDay.objects.create(
                revision=revision,
                day_number=1,
                date=itinerary_lead.travel.travel_start,
                title="Duplicate",
            )

    response = client.post(
        reverse("travel:itinerary_day_save", args=[revision.pk]),
        {
            "day_number": "2",
            "date": (itinerary_lead.travel.travel_start - dt.timedelta(days=1)).isoformat(),
            "title": "Out of range",
        },
    )
    assert response.status_code == 302
    assert not revision.days.filter(day_number=2).exists()


@pytest.mark.django_db
def test_finalize_requires_shared_status_and_is_audited(client, org, itinerary_lead):
    client.force_login(org["owner"])
    revision = ItineraryRevision.objects.create(
        lead=itinerary_lead,
        version=1,
        title="Draft",
        status=ItineraryRevision.Status.DRAFT,
        created_by=org["owner"],
    )
    draft_finalize = client.post(reverse("travel:itinerary_finalize", args=[revision.pk]))
    assert draft_finalize.status_code == 302
    revision.refresh_from_db()
    assert revision.status == ItineraryRevision.Status.DRAFT

    revision.status = ItineraryRevision.Status.SHARED
    revision.save(update_fields=["status"])
    final = client.post(reverse("travel:itinerary_finalize", args=[revision.pk]))
    assert final.status_code == 302
    revision.refresh_from_db()
    assert revision.status == ItineraryRevision.Status.FINAL
    assert revision.finalized_at is not None
    assert AuditEvent.objects.filter(action="travel.itinerary_finalized").exists()


@pytest.mark.django_db
def test_out_of_scope_user_cannot_share_edit_or_finalize(client, org, itinerary_lead):
    revision = ItineraryRevision.objects.create(
        lead=itinerary_lead,
        version=1,
        title="Draft",
        created_by=org["sales_a"],
    )
    ItineraryDay.objects.create(
        revision=revision,
        day_number=1,
        date=itinerary_lead.travel.travel_start,
        title="Arrival",
    )
    client.force_login(org["sales_b"])

    assert client.post(reverse("travel:itinerary_share", args=[revision.pk])).status_code == 404
    assert client.post(reverse("travel:itinerary_finalize", args=[revision.pk])).status_code == 403
    assert (
        client.post(
            reverse("travel:itinerary_day_save", args=[revision.pk]),
            {"day_number": "1", "title": "Changed", "date": itinerary_lead.travel.travel_start.isoformat()},
        ).status_code
        == 404
    )
    revision.refresh_from_db()
    assert revision.status == ItineraryRevision.Status.DRAFT
    assert revision.days.get(day_number=1).title == "Arrival"


@pytest.mark.django_db
def test_shared_and_final_revisions_cannot_be_mutated_directly(itinerary_lead, org):
    revision = ItineraryRevision.objects.create(
        lead=itinerary_lead,
        version=1,
        title="Shared",
        status=ItineraryRevision.Status.DRAFT,
        created_by=org["owner"],
    )
    day = ItineraryDay.objects.create(
        revision=revision,
        day_number=1,
        date=itinerary_lead.travel.travel_start,
        title="Arrival",
    )
    revision.status = ItineraryRevision.Status.SHARED
    revision.save(update_fields=["status"])
    revision.title = "Changed title"
    with pytest.raises(ValueError):
        revision.save(update_fields=["title"])
    day.title = "Changed day"
    with pytest.raises(ValueError):
        day.save(update_fields=["title"])

    revision.status = ItineraryRevision.Status.FINAL
    revision.title = "Shared"
    revision.save(update_fields=["status", "title"])
    revision.title = "Changed final"
    with pytest.raises(ValueError):
        revision.save(update_fields=["title"])
