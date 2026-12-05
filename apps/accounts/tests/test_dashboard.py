from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.followups.models import FollowUp
from apps.leads.models import Activity
from apps.travel.models import ManualTravelService
from conftest import make_customer, make_lead


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("role", "selected_branch", "visible_routes"),
    [
        ("owner", "branch_b", {"Terminal 3"}),
        ("manager_a", "branch_b", {"Terminal 1", "Terminal 2"}),
        ("sales_a", None, {"Terminal 1"}),
    ],
)
def test_dashboard_transfers_follow_enquiry_scope(client, org, travel_pipeline, role, selected_branch, visible_routes):
    tomorrow = timezone.now() + timedelta(days=1)
    assignments = [("branch_a", "sales_a"), ("branch_a", "sales_a2"), ("branch_b", "sales_b")]
    for index, (branch, salesperson) in enumerate(assignments, start=1):
        assignee = org[salesperson]
        customer = make_customer(f"Traveller {index}", f"+91987654321{index}", org[branch], assignee)
        lead = make_lead(customer, travel_pipeline)
        ManualTravelService.objects.create(
            lead=lead,
            kind=ManualTravelService.Kind.TRANSPORT,
            status=ManualTravelService.Status.CONFIRMED,
            transport_type=ManualTravelService.TransportType.PICKUP,
            origin=f"Terminal {index}",
            destination="Hotel",
            provider="Airport transfers",
            starts_at=tomorrow,
            created_by=assignee,
        )

    client.force_login(org[role])
    params = {"branch": org[selected_branch].pk} if selected_branch else {}
    response = client.get(reverse("dashboard"), params)

    assert response.status_code == 200
    assert {transfer.origin for transfer in response.context["transfers"]} == visible_routes


@pytest.mark.django_db
def test_dashboard_mark_done_is_scoped_and_safe_to_repeat(client, org, travel_pipeline):
    assignee = org["sales_a"]
    customer = make_customer("Bali traveller", "+919876543210", org["branch_a"], assignee)
    lead = make_lead(customer, travel_pipeline)
    followup = FollowUp.objects.create(
        lead=lead, branch=lead.branch, assigned_to=assignee, created_by=assignee, due_at=timezone.now()
    )
    url = reverse("followups:mark_done", args=[lead.pk, followup.pk])
    form = {"lead_version": lead.updated_at.isoformat(), "next": reverse("dashboard")}
    client.force_login(org["sales_b"])
    assert client.post(url, form).status_code == 404

    client.force_login(assignee)
    page = client.get(reverse("dashboard"))
    assert url in page.content.decode()
    assert client.get(url).status_code == 405
    result = client.post(url, form, follow=True)
    assert "Follow-up marked done." in result.content.decode()
    assert result.context["trends"]["done"]["summary"].endswith(", 1")
    followup.refresh_from_db()
    completed_at = followup.completed_at
    assert followup.status == FollowUp.Status.DONE and followup.completed_by == assignee
    assert not lead.activities.filter(kind=Activity.Kind.CONTACT).exists()

    repeated = client.post(url, form, follow=True)
    assert "nothing was saved" in repeated.content.decode()
    followup.refresh_from_db()
    assert followup.completed_at == completed_at


@pytest.mark.django_db
def test_workspace_search_results_use_existing_record_scope(client, org, travel_pipeline):
    local_customer = make_customer("Island traveller A", "+919876543210", org["branch_a"], org["sales_a"])
    other_customer = make_customer("Island traveller B", "+919876543211", org["branch_b"], org["sales_b"])
    local_enquiry = make_lead(local_customer, travel_pipeline)
    other_enquiry = make_lead(other_customer, travel_pipeline)

    client.force_login(org["sales_a"])
    response = client.get(reverse("accounts:workspace_search"), {"q": "Island", "fragment": "1"})
    assert response.status_code == 200
    assert list(response.context["customers"]) == [local_customer]
    assert list(response.context["enquiries"]) == [local_enquiry]
    assert response.context["show_departures"] is False

    client.force_login(org["owner"])
    response = client.get(reverse("accounts:workspace_search"), {"q": "Island"})
    assert {enquiry.pk for enquiry in response.context["enquiries"]} == {local_enquiry.pk, other_enquiry.pk}
    assert response.context["show_departures"] is True
