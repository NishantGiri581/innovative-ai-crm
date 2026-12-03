import datetime as dt
import uuid
from decimal import Decimal

import pytest
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.leads.models import Activity, Lead
from apps.travel.models import TravelEnquiry
from conftest import make_customer, make_lead

TODAY = timezone.localdate()


@pytest.fixture
def trip(org, travel_pipeline):
    rahul = make_customer("Rahul Verma", "+919876501234", org["branch_a"], org["sales_a"])
    return {**org, "pipeline": travel_pipeline, "rahul": rahul}


def _travel_payload(**overrides):
    start = TODAY + dt.timedelta(days=30)
    data = {
        "source": "whatsapp",
        "requirement": "Goa family package",
        "expected_value": "",
        "creation_token": str(uuid.uuid4()),
        "travel-destination": " Goa ",
        "travel-departure_city": "Mumbai",
        "travel-travel_start": start.isoformat(),
        "travel-travel_end": (start + dt.timedelta(days=4)).isoformat(),
        "travel-travellers": "4",
        "travel-budget": "50000",
        "travel-package_requirements": "3-star hotel, breakfast, airport transfers",
        "travel-itinerary_notes": "North Goa beaches, one day South Goa",
    }
    data.update(overrides)
    return data


def _create_url(t):
    return reverse("leads:create") + f"?customer={t['rahul'].pk}&pipeline={t['pipeline'].pk}"


def _create(client, t, **overrides):
    client.force_login(t["sales_a"])
    return client.post(_create_url(t), _travel_payload(branch=t["branch_a"].pk, **overrides))


# ---------- enquiry ----------


@pytest.mark.django_db
def test_travel_enquiry_saves_linked_record(client, trip):
    response = _create(client, trip)
    assert response.status_code == 302
    lead = Lead.objects.get(customer=trip["rahul"])
    assert lead.pipeline.is_travel and lead.stage.key == "new" and lead.source == "whatsapp"
    travel = lead.travel
    assert travel.destination == "Goa" and travel.travellers == 4
    assert travel.budget == Decimal("50000") and travel.quoted_amount is None
    page = client.get(reverse("leads:detail", args=[lead.pk])).content.decode()
    assert "Goa" in page and "Record quote" in page


@pytest.mark.django_db
def test_travel_form_shown_only_for_travel_pipeline(client, trip, other_pipeline):
    client.force_login(trip["sales_a"])
    other_pipeline_url = reverse("leads:create") + f"?customer={trip['rahul'].pk}&pipeline={other_pipeline.pk}"
    assert client.get(other_pipeline_url).context["travel_form"] is None
    assert client.get(_create_url(trip)).context["travel_form"] is not None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "overrides,field",
    [
        (
            {
                "travel-travel_end": (TODAY + dt.timedelta(days=10)).isoformat(),
                "travel-travel_start": (TODAY + dt.timedelta(days=20)).isoformat(),
            },
            "travel_end",
        ),
        ({"travel-travel_start": (TODAY - dt.timedelta(days=1)).isoformat(), "travel-travel_end": ""}, "travel_start"),
        (
            {"travel-travel_start": (TODAY + dt.timedelta(days=365 * 4)).isoformat(), "travel-travel_end": ""},
            "travel_start",
        ),
        ({"travel-travel_start": "", "travel-travel_end": (TODAY + dt.timedelta(days=3)).isoformat()}, "travel_start"),
        ({"travel-travellers": "0"}, "travellers"),
        ({"travel-budget": "-100"}, "budget"),
        ({"travel-budget": "abc"}, "budget"),
        ({"travel-destination": "   "}, "destination"),
        ({"travel-travel_start": "2026-02-30"}, "travel_start"),
    ],
)
def test_invalid_travel_details_rejected(client, trip, overrides, field):
    response = _create(client, trip, **overrides)
    assert response.status_code == 200
    assert field in response.context["travel_form"].errors
    assert not Lead.objects.exists()


@pytest.mark.django_db
def test_db_rejects_end_before_start(trip):
    lead = make_lead(trip["rahul"], trip["pipeline"])
    with pytest.raises(IntegrityError):
        TravelEnquiry.objects.create(
            lead=lead, destination="Goa", travel_start=TODAY, travel_end=TODAY - dt.timedelta(days=1)
        )


@pytest.mark.django_db
def test_editing_old_enquiry_with_past_dates_is_allowed(client, trip):
    lead = make_lead(trip["rahul"], trip["pipeline"])
    past = TODAY - dt.timedelta(days=10)
    TravelEnquiry.objects.create(lead=lead, destination="Goa", travel_start=past, travel_end=past, travellers=2)
    lead.refresh_from_db()
    client.force_login(trip["sales_a"])
    payload = {
        "source": "phone",
        "requirement": "Goa",
        "version": lead.updated_at.isoformat(),
        "travel-destination": "Goa",
        "travel-travel_start": past.isoformat(),
        "travel-travel_end": past.isoformat(),
        "travel-travellers": "3",
    }
    assert client.post(reverse("leads:update", args=[lead.pk]), payload).status_code == 302
    assert TravelEnquiry.objects.get(pk=lead.pk).travellers == 3


# ---------- quote ----------


def _quote(client, lead, **overrides):
    data = {"quoted_amount": "45000", "quote_currency": "INR", "quote_shared_on": TODAY.isoformat()}
    data.update(overrides)
    return client.post(reverse("leads:record_quote", args=[lead.pk]), data)


@pytest.mark.django_db
def test_enquiry_to_quote_to_follow_up_flow(client, trip):
    """Travel enquiry → requirements → quote (₹45,000) → follow-up. Booking confirmation arrives in phase 5."""
    _create(client, trip)
    lead = Lead.objects.get(customer=trip["rahul"])
    stages = {s.key: s for s in lead.pipeline.stages.all()}

    client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": stages["requirements"].pk})
    assert _quote(client, lead).status_code == 302
    lead.refresh_from_db()
    assert lead.stage.key == "quote_shared"
    travel = TravelEnquiry.objects.get(pk=lead.pk)
    assert travel.quoted_amount == Decimal("45000.00") and travel.quote_currency == "INR"
    assert travel.quote_shared_on == TODAY
    assert lead.activities.filter(kind=Activity.Kind.QUOTE).exists()
    event = AuditEvent.objects.get(action="travel.quote_recorded")
    assert event.changes["quoted_amount"] == [None, "45000.00"]

    client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": stages["follow_up"].pk})
    lead.refresh_from_db()
    assert lead.stage.key == "follow_up" and lead.status == "open"

    # Updating the quote later does not move the lead backwards.
    _quote(client, lead, quoted_amount="42000")
    lead.refresh_from_db()
    assert lead.stage.key == "follow_up"
    assert TravelEnquiry.objects.get(pk=lead.pk).quoted_amount == Decimal("42000.00")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "overrides",
    [
        {"quoted_amount": "0"},
        {"quoted_amount": "-1"},
        {"quoted_amount": "1000000000000"},
        {"quote_shared_on": (TODAY + dt.timedelta(days=1)).isoformat()},
        {"quote_currency": "XYZ"},
    ],
)
def test_invalid_quote_rejected(client, trip, overrides):
    _create(client, trip)
    lead = Lead.objects.get(customer=trip["rahul"])
    _quote(client, lead, **overrides)
    assert TravelEnquiry.objects.get(pk=lead.pk).quoted_amount is None
    lead.refresh_from_db()
    assert lead.stage.key == "new"


@pytest.mark.django_db
def test_quote_on_non_travel_enquiry_rejected(client, trip, other_pipeline):
    lead = make_lead(trip["rahul"], other_pipeline)
    client.force_login(trip["sales_a"])
    _quote(client, lead)
    assert not TravelEnquiry.objects.filter(pk=lead.pk).exists()


@pytest.mark.django_db
def test_quote_on_other_branch_enquiry_404(client, trip):
    lead = make_lead(trip["rahul"], trip["pipeline"])
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    client.force_login(trip["manager_b"])
    assert _quote(client, lead).status_code == 404
    client.force_login(trip["sales_a2"])
    assert _quote(client, lead).status_code == 404
    assert TravelEnquiry.objects.get(pk=lead.pk).quoted_amount is None


@pytest.mark.django_db
def test_db_requires_complete_quote(trip):
    lead = make_lead(trip["rahul"], trip["pipeline"])
    with pytest.raises(IntegrityError):
        TravelEnquiry.objects.create(lead=lead, destination="Goa", quoted_amount=Decimal("100"))


@pytest.mark.django_db
def test_travel_list_and_board_show_trip(client, trip):
    _create(client, trip)
    client.force_login(trip["owner"])
    html = client.get(reverse("leads:list")).content.decode()
    assert "Goa · 4 pax" in html
    html = client.get(reverse("leads:board") + f"?pipeline={trip['pipeline'].pk}").content.decode()
    assert "Goa · 4 pax" in html


@pytest.mark.django_db
def test_other_pipeline_workflow_still_works_with_travel_enabled(client, trip, other_pipeline):
    client.force_login(trip["sales_a"])
    url = reverse("leads:create") + f"?customer={trip['rahul'].pk}&pipeline={other_pipeline.pk}"
    payload = {
        "source": "walk_in",
        "requirement": "iPhone 16",
        "creation_token": str(uuid.uuid4()),
        "branch": trip["branch_a"].pk,
    }
    assert client.post(url, payload).status_code == 302
    lead = Lead.objects.get(requirement="iPhone 16")
    assert lead.pipeline == other_pipeline and not TravelEnquiry.objects.filter(pk=lead.pk).exists()


@pytest.mark.django_db
def test_travel_form_on_29_february(trip, monkeypatch):
    from apps.travel import forms as travel_forms

    monkeypatch.setattr(travel_forms.timezone, "localdate", lambda: dt.date(2028, 2, 29))
    form = travel_forms.TravelEnquiryForm(
        {"destination": "Goa", "travellers": "2", "travel_start": "2028-03-10", "travel_end": "2028-03-12"}
    )
    assert form.is_valid(), form.errors


@pytest.mark.django_db
def test_quote_on_closed_travel_enquiry_refused(client, trip):
    lead = make_lead(trip["rahul"], trip["pipeline"], stage_key="lost")
    TravelEnquiry.objects.create(lead=lead, destination="Goa")
    client.force_login(trip["sales_a"])
    _quote(client, lead)
    assert TravelEnquiry.objects.get(pk=lead.pk).quoted_amount is None


@pytest.mark.django_db
def test_quote_date_before_enquiry_rejected(client, trip):
    _create(client, trip)
    lead = Lead.objects.get(customer=trip["rahul"])
    _quote(client, lead, quote_shared_on=(TODAY - dt.timedelta(days=1)).isoformat())
    assert TravelEnquiry.objects.get(pk=lead.pk).quoted_amount is None


@pytest.mark.django_db
def test_db_rejects_more_than_999_travellers(trip):
    lead = make_lead(trip["rahul"], trip["pipeline"])
    with pytest.raises(IntegrityError):
        TravelEnquiry.objects.create(lead=lead, destination="Goa", travellers=1000)
