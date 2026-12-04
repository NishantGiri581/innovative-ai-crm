"""The public website enquiry form: intake logic (apps.integrations.services) and the public
HTTP endpoint it's wired to."""

from __future__ import annotations

import pytest
from django.urls import reverse

from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.integrations import services
from apps.integrations.forms import WebsiteEnquiryForm
from apps.integrations.models import InboundEvent, IntegrationSettings, PublicIntakeAttempt
from apps.leads.models import Lead


def _data(**overrides):
    data = {
        "name": "Vikram Rao",
        "phone": "9988776655",
        "email": "",
        "destination": "Goa",
        "travel_start": "",
        "travel_end": "",
        "travellers": "2",
        "budget": "85000",
        "message": "Found you on Instagram.",
        "website": "",
    }
    data.update(overrides)
    return data


def _enable(branch):
    settings_row = IntegrationSettings.current()
    settings_row.website_enabled = True
    settings_row.website_intake_branch = branch
    settings_row.save()
    return settings_row


def _submit(client, data, **extra):
    url = reverse("public_intake:website_enquiry")
    token = client.get(url).context["token"]
    return client.post(url, {**data, "submission_token": token}, **extra)


@pytest.fixture
def intake_ready(org, travel_pipeline):
    _enable(org["branch_a"])
    return org


@pytest.mark.django_db
def test_form_rejects_a_filled_honeypot():
    form = WebsiteEnquiryForm(_data(website="http://spam.example"))
    assert not form.is_valid()
    assert "website" in form.errors


@pytest.mark.django_db
def test_form_normalizes_and_validates_phone():
    form = WebsiteEnquiryForm(_data(phone="9988776655"))
    assert form.is_valid(), form.errors
    assert form.cleaned_data["phone"] == "+919988776655"


@pytest.mark.django_db
def test_creates_customer_and_a_travel_lead_sourced_from_website(intake_ready):
    form = WebsiteEnquiryForm(_data())
    assert form.is_valid(), form.errors
    lead = services.intake_website_enquiry(form.cleaned_data, "203.0.113.5")

    assert lead.source == Lead.Source.WEBSITE
    assert lead.branch == intake_ready["branch_a"]
    assert lead.assigned_to.role == "sales"
    assert lead.assigned_to.branches.filter(pk=intake_ready["branch_a"].pk).exists()
    assert lead.pipeline.preset == "travel"
    assert lead.customer.phone == "+919988776655"
    assert lead.travel.destination == "Goa"
    assert lead.travel.travellers == 2
    # A first follow-up is scheduled automatically so the enquiry doesn't go cold.
    followup = FollowUp.objects.get(lead=lead)
    assert followup.status == "pending"


@pytest.mark.django_db
def test_captures_the_customers_email_on_the_customer_record(intake_ready):
    form = WebsiteEnquiryForm(_data(email="vikram@example.com"))
    assert form.is_valid(), form.errors
    lead = services.intake_website_enquiry(form.cleaned_data, "203.0.113.5")
    assert lead.customer.email == "vikram@example.com"


@pytest.mark.django_db
def test_reuses_the_existing_customer_by_phone_instead_of_duplicating(intake_ready):
    form = WebsiteEnquiryForm(_data())
    assert form.is_valid()
    first = services.intake_website_enquiry(form.cleaned_data, "203.0.113.5")

    form2 = WebsiteEnquiryForm(_data(destination="Maldives"))
    assert form2.is_valid()
    second = services.intake_website_enquiry(form2.cleaned_data, "203.0.113.5")

    assert Customer.objects.filter(phone="+919988776655").count() == 1
    assert second.customer_id == first.customer_id
    # Continuity: the same staff member who already has this customer gets the new enquiry too.
    assert second.assigned_to_id == first.assigned_to_id
    assert second.pk != first.pk


@pytest.mark.django_db
def test_round_robins_across_sales_staff_in_the_intake_branch(org, travel_pipeline):
    _enable(org["branch_a"])
    assignees = set()
    for i in range(4):
        form = WebsiteEnquiryForm(_data(phone=f"998877660{i}", destination="Kerala"))
        assert form.is_valid()
        lead = services.intake_website_enquiry(form.cleaned_data, "203.0.113.5")
        assignees.add(lead.assigned_to_id)
    # sales_a and sales_a2 are both in branch_a: both should get at least one lead across 4 tries.
    assert {org["sales_a"].pk, org["sales_a2"].pk} <= assignees


@pytest.mark.django_db
def test_refuses_when_the_integration_is_turned_off(org, travel_pipeline):
    form = WebsiteEnquiryForm(_data())
    assert form.is_valid()
    with pytest.raises(services.WebsiteIntakeError):
        services.intake_website_enquiry(form.cleaned_data, "203.0.113.5")
    assert not Customer.objects.exists()


@pytest.mark.django_db
def test_refuses_when_no_intake_branch_is_configured(org, travel_pipeline):
    settings_row = IntegrationSettings.current()
    settings_row.website_enabled = True
    settings_row.save()
    form = WebsiteEnquiryForm(_data())
    assert form.is_valid()
    with pytest.raises(services.WebsiteIntakeError):
        services.intake_website_enquiry(form.cleaned_data, "203.0.113.5")


@pytest.mark.django_db
def test_falls_back_to_the_default_pipeline_when_no_destination_given(org, other_pipeline):
    _enable(org["branch_a"])
    form = WebsiteEnquiryForm(_data(destination=""))
    assert form.is_valid()
    lead = services.intake_website_enquiry(form.cleaned_data, "203.0.113.5")
    assert lead.pipeline == other_pipeline
    assert not hasattr(lead, "travel")


# ------------------------------------------------------------------ HTTP endpoint


@pytest.mark.django_db
def test_public_endpoint_creates_a_lead_with_no_login(client, intake_ready):
    response = _submit(client, _data())
    assert response.status_code == 200
    assert b"Thanks" in response.content
    assert Lead.objects.filter(source=Lead.Source.WEBSITE).exists()


@pytest.mark.django_db
def test_public_endpoint_ignores_a_filled_honeypot(client, intake_ready):
    response = _submit(client, _data(website="http://spam.example"))
    assert response.status_code == 200
    assert not Lead.objects.exists()


@pytest.mark.django_db
def test_public_endpoint_rate_limits_by_ip(client, intake_ready, settings):
    settings.CRM_PUBLIC_INTAKE_MAX_PER_IP = 2
    for i in range(2):
        _submit(client, _data(phone=f"99887766{i}0"), REMOTE_ADDR="203.0.113.9")
    assert PublicIntakeAttempt.objects.filter(ip_address="203.0.113.9").count() == 2
    before = Lead.objects.count()
    response = _submit(client, _data(phone="9988776699"), REMOTE_ADDR="203.0.113.9")
    assert response.status_code == 200
    assert Lead.objects.count() == before  # the third attempt from the same IP was refused


@pytest.mark.django_db
def test_public_endpoint_get_shows_the_form(client):
    response = client.get(reverse("public_intake:website_enquiry"))
    assert response.status_code == 200
    assert b"<form" in response.content


@pytest.mark.django_db
def test_public_form_requires_a_valid_signature_and_deduplicates_the_signed_submission(client, intake_ready):
    url = reverse("public_intake:website_enquiry")
    token = client.get(url, {"utm_campaign": "winter", "referral": "newsletter"}).context["token"]
    assert b"Thanks" not in client.post(url, _data(submission_token=token + "bad")).content
    assert not Lead.objects.exists()
    first_post = _data(submission_token=token, utm_campaign="untrusted")
    assert b"Thanks" in client.post(url, first_post).content
    assert b"Thanks" in client.post(url, first_post).content
    event = InboundEvent.objects.get(provider="website")
    assert event.attribution == {"utm_campaign": "winter", "referral": "newsletter"}
    assert event.lead == Lead.objects.get()
