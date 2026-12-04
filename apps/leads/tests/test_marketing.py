"""Phase 29. Tests use fictional contacts and local automation only."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.followups.models import FollowUp
from apps.integrations.models import OutboundTask
from apps.leads.models import Activity, Lead
from conftest import make_customer, make_lead

pytestmark = pytest.mark.django_db


@pytest.fixture
def campaign_data(org, travel_pipeline):
    from apps.marketing.models import Campaign

    lead = make_lead(
        make_customer("Synthetic Guest", "+919888776655", org["branch_a"], org["sales_a"]), travel_pipeline
    )
    lead.customer.email = "synthetic@example.test"
    lead.customer.save(update_fields=["email"])
    campaign = Campaign.objects.create(branch=lead.branch, name="Spring", code="spring", cost=Decimal("200.00"))
    return lead, campaign


def test_explicit_consent_contact_change_and_cross_branch_suppression(rf, campaign_data, org, travel_pipeline):
    from apps.marketing import services

    lead, campaign = campaign_data
    customer = lead.customer
    owner = rf.post("/")
    owner.user = org["owner"]
    services.record_attribution(lead, campaign_code=campaign.code, referral="partner-a")
    assert not services.campaign_audience(campaign, owner.user, "email").exists()

    services.set_consent(owner, customer.pk, "email", "grant", "Explicit opt-in at the office")
    assert list(services.campaign_audience(campaign, owner.user, "email")) == [customer]
    customer.email = "changed@example.test"
    customer.save(update_fields=["email"])
    assert not services.campaign_audience(campaign, owner.user, "email").exists()
    customer.email = "synthetic@example.test"
    customer.save(update_fields=["email"])

    duplicate = make_customer("Other branch", "+919888776656", org["branch_b"], org["sales_b"])
    duplicate.email = customer.email.upper()
    duplicate.save(update_fields=["email"])
    other = rf.post("/")
    other.user = org["manager_b"]
    services.set_consent(other, duplicate.pk, "email", "revoke", "Asked to stop email")
    assert not services.campaign_audience(campaign, owner.user, "email").exists()
    assert not OutboundTask.objects.exists()
    assert not AuditEvent.objects.filter(changes__icontains="synthetic@example.test").exists()


def test_branch_permissions_prevent_sales_opt_ins_and_cross_branch_campaign_access(client, org, campaign_data):
    lead, campaign = campaign_data
    url = reverse("marketing:consent", args=[lead.customer_id])
    campaign_url = reverse("marketing:campaign", args=[campaign.pk])
    data = {"action": "grant", "channel": "email", "evidence": "Synthetic explicit consent"}
    client.force_login(org["sales_a"])
    assert client.post(url, data).status_code == 403
    client.force_login(org["manager_b"])
    assert client.post(url, data).status_code == 404
    assert client.get(campaign_url).status_code == 404
    client.force_login(org["manager_a"])
    assert client.post(url, data).status_code == 302


def test_score_is_explainable_idempotent_and_campaign_costs_are_exact(campaign_data, org):
    from apps.marketing import services

    lead, campaign = campaign_data
    services.record_attribution(lead, campaign_code=campaign.code, referral="partner-a")
    first_score = services.refresh_score(lead)
    assert first_score.total == sum(first_score.breakdown.values())
    assert first_score.breakdown["attribution"] > 0
    assert services.refresh_score(lead).pk == first_score.pk
    assert AuditEvent.objects.filter(action="marketing.scored").count() == 1
    assert services.record_attribution(lead, campaign_code="different").campaign_code == campaign.code
    stats = services.campaign_stats(campaign)
    assert stats["leads"] == 1
    assert stats["cost_per_lead"] == Decimal("200.00")
    assert stats["cost_per_booking"] is None


def test_sla_routes_ineligible_staff_schedules_once_and_escalates_at_deadline(campaign_data, org):
    from apps.marketing.models import Escalation, WorkflowPolicy
    from apps.marketing.workflows import evaluate

    lead, _ = campaign_data
    WorkflowPolicy.objects.create(branch=lead.branch, enabled=True, first_response_minutes=30)
    org["sales_a"].is_active = False
    org["sales_a"].save(update_fields=["is_active"])
    deadline = lead.created_at + timedelta(minutes=30)
    Activity.objects.create(lead=lead, kind=Activity.Kind.CONTACT, actor=None, body="Inbound message only")
    evaluate(lead.pk, now=deadline - timedelta(seconds=1))
    lead.refresh_from_db()
    assert lead.assigned_to == org["sales_a2"]
    assert FollowUp.objects.get(lead=lead).due_at == deadline
    assert not Escalation.objects.exists()

    evaluate(lead.pk, now=deadline)
    evaluate(lead.pk, now=deadline + timedelta(minutes=1))
    escalation = Escalation.objects.get(lead=lead)
    assert escalation.recipient == org["manager_a"]
    assert AuditEvent.objects.filter(action="marketing.sla_escalated").count() == 1
    assert FollowUp.objects.filter(lead=lead).count() == 1

    org["manager_a"].is_active = False
    org["manager_a"].save(update_fields=["is_active"])
    evaluate(lead.pk, now=deadline + timedelta(minutes=1))
    escalation.refresh_from_db()
    assert escalation.recipient == org["owner"]
    assert AuditEvent.objects.filter(action="marketing.sla_rerouted").count() == 1

    Activity.objects.create(lead=lead, kind=Activity.Kind.CONTACT, actor=org["sales_a2"], created_at=deadline)
    evaluate(lead.pk, now=deadline + timedelta(minutes=2))
    escalation.refresh_from_db()
    assert escalation.resolved_at is not None
    assert not OutboundTask.objects.exists()


def test_reinstatement_rechecks_other_branches_and_separates_channels(rf, campaign_data, org, travel_pipeline):
    from apps.marketing import services
    from apps.marketing.models import Campaign

    lead, campaign = campaign_data
    duplicate = make_customer("Other branch", "+919888776656", org["branch_b"], org["sales_b"])
    duplicate.email = lead.customer.email
    duplicate.save(update_fields=["email"])
    another = make_lead(duplicate, travel_pipeline)
    campaign_b = Campaign.objects.create(branch=org["branch_b"], code=campaign.code, name="Other spring")
    services.record_attribution(lead, campaign_code=campaign.code)
    services.record_attribution(another, campaign_code=campaign_b.code)
    owner = rf.post("/")
    owner.user = org["owner"]
    for customer in (lead.customer, duplicate):
        services.set_consent(owner, customer.pk, "email", "grant", "Explicit email opt-in")
    services.set_consent(owner, lead.customer_id, "whatsapp", "grant", "Explicit WhatsApp opt-in")
    services.set_consent(owner, lead.customer_id, "email", "revoke", "Withdraw email")
    assert not services.campaign_audience(campaign_b, owner.user, "email").exists()
    assert services.campaign_audience(campaign, owner.user, "whatsapp").exists()
    with pytest.raises(ValueError, match="suppressed"):
        services.set_consent(owner, duplicate.pk, "email", "grant", "Direct grant must fail")
    services.set_consent(owner, lead.customer_id, "email", "reinstate", "Fresh affirmative email opt-in")
    assert services.campaign_audience(campaign, owner.user, "email").exists()
    assert not services.campaign_audience(campaign_b, owner.user, "email").exists()


def test_bookings_and_segments_are_branch_and_customer_scoped(client, rf, campaign_data, org, travel_pipeline):
    from apps.marketing import services
    from apps.sales.models import Deal
    from apps.travel.models import TravelBooking

    lead, campaign = campaign_data
    services.record_attribution(lead, campaign_code=campaign.code, referral="partner-winter")
    services.refresh_score(lead)
    other = make_lead(make_customer("Other branch", "+919888776658", org["branch_b"], org["sales_b"]), travel_pipeline)
    services.record_attribution(other, campaign_code=campaign.code, referral="outside")
    today = timezone.localdate()
    deal = Deal.objects.create(
        lead=lead,
        customer=lead.customer,
        branch=lead.branch,
        assigned_to=lead.assigned_to,
        closed_by=org["owner"],
        won_on=today,
        amount=Decimal("1000.00"),
    )
    booking = TravelBooking.objects.create(
        deal=deal,
        reference="SYNTHETIC-29",
        destination="Goa",
        trip_start=today,
        trip_end=today,
    )
    owner = rf.post("/")
    owner.user = org["owner"]
    services.set_consent(owner, lead.customer_id, "email", "grant", "Explicit opt-in")
    same_branch = make_customer("Same destination", "+919888776657", org["branch_a"], org["sales_a"])
    same_branch.email = lead.customer.email.upper()
    same_branch.save(update_fields=["email"])
    same_lead = make_lead(same_branch, travel_pipeline)
    services.record_attribution(same_lead, campaign_code=campaign.code)
    services.set_consent(owner, same_branch.pk, "email", "grant", "Separate confirmation")
    assert services.campaign_stats(campaign)["cost_per_booking"] == Decimal("200.00")
    client.force_login(org["manager_a"])
    url = reverse("marketing:campaign", args=[campaign.pk])
    response = client.get(url)
    assert response.status_code == 200
    assert b"partner-winter" in response.content
    assert b"outside" not in response.content
    assert response.context["audience"].paginator.count == 1
    assert client.get(url, {"minimum_score": 100}).context["audience"].paginator.count == 0
    booking.status = TravelBooking.Status.CANCELLED
    booking.save(update_fields=["status"])
    assert services.campaign_stats(campaign)["bookings"] == 0


def test_worker_prioritizes_due_sla_and_ignores_an_already_answered_enquiry(campaign_data, org, travel_pipeline):
    from apps.marketing.models import Escalation, WorkflowPolicy
    from apps.marketing.workflows import evaluate, run

    lead, _ = campaign_data
    WorkflowPolicy.objects.create(branch=lead.branch, enabled=True, first_response_minutes=30)
    age = timezone.now() - timedelta(hours=2)
    Lead.objects.filter(pk=lead.pk).update(created_at=age)
    recent = make_lead(make_customer("Newer", "+919888776659", org["branch_a"], org["sales_a"]), travel_pipeline)
    assert run(limit=1) == 1
    assert Escalation.objects.filter(lead=lead).exists()
    assert not FollowUp.objects.filter(lead=recent).exists()
    Activity.objects.create(lead=recent, kind=Activity.Kind.CONTACT, actor=org["sales_a"])
    evaluate(recent.pk, now=timezone.now() + timedelta(hours=1))
    assert not Escalation.objects.filter(lead=recent).exists()
    assert not FollowUp.objects.filter(lead=recent).exists()


def test_local_draft_is_disabled_by_default_and_never_sends(client, settings, campaign_data, org):
    from apps.marketing.models import CampaignDraft

    _, campaign = campaign_data
    client.force_login(org["manager_a"])
    suggest = reverse("marketing:draft", args=[campaign.pk])
    assert client.post(suggest, {"mode": "suggest"}).status_code == 404
    settings.CRM_MARKETING_ASSISTANT_ENABLED = True
    assert client.post(suggest, {"mode": "suggest"}).status_code == 302
    draft = CampaignDraft.objects.get()
    url = reverse("marketing:draft_approve", args=[campaign.pk, draft.pk])
    assert client.post(url, {"approved": "on"}).status_code == 403
    client.force_login(org["owner"])
    assert client.post(url).status_code == 302
    draft.refresh_from_db()
    assert draft.approved_at is None
    assert client.post(url, {"approved": "on"}).status_code == 302
    draft.refresh_from_db()
    assert draft.approved_by == org["owner"]
    assert not OutboundTask.objects.exists()


def test_inbound_attribution_uses_campaign_id_before_utm_and_does_not_infer_consent(campaign_data):
    from apps.integrations.inbound import intake_website
    from apps.integrations.models import IntegrationSettings
    from apps.marketing.models import Attribution, Consent

    _, campaign = campaign_data
    row = IntegrationSettings.current()
    row.website_enabled = True
    row.website_intake_branch = campaign.branch
    row.save()
    lead = intake_website(
        {"name": "Synthetic inbound", "phone": "+919888776669", "email": "inbound@example.test"},
        attribution={"campaign_id": "Spring", "utm_campaign": "general", "referral": "partner-new"},
    )
    entry = Attribution.objects.get(lead=lead)
    assert entry.campaign_code == "spring" and entry.referral == "partner-new"
    assert entry.event_id is not None
    assert not Consent.objects.exists()
