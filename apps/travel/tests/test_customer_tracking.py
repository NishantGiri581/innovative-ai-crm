from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from conftest import make_customer, make_lead

pytestmark = pytest.mark.django_db
PDF = b"%PDF-1.7\nExample customer document\n%%EOF"


def test_expiry_day_is_inclusive():
    from apps.travel.tracking_models import expiry_notice

    today = timezone.localdate()
    assert expiry_notice(today, today) == "Expires today"
    assert expiry_notice(today - timedelta(days=1), today) == "Expired"


@pytest.fixture
def customer(org, settings):
    from cryptography.fernet import Fernet

    settings.CRM_TRAVEL_DATA_KEYS = Fernet.generate_key().decode()
    return make_customer("Tracking guest", "+919800003021", org["branch_a"], org["sales_a"])


def url(customer, action, *args):
    return reverse(f"travel:tracking_{action}", args=[customer.pk, *args])


def grant(client, customer, org):
    client.force_login(org["owner"])
    assert client.post(url(customer, "consent"), {"action": "grant", "confirmed": "on"}).status_code == 302


def upload(client, customer, name="record.pdf", content=PDF, mime="application/pdf"):
    return client.post(
        url(customer, "document"),
        {"kind": "passport", "reference": "Private-Ref-42", "file": SimpleUploadedFile(name, content, mime)},
    )


@pytest.mark.parametrize(
    ("name", "content", "mime"),
    [
        ("record.exe", PDF, "application/pdf"),
        ("record.pdf", b"<html>Bad</html>", "application/pdf"),
        ("record.pdf", PDF, "text/html"),
    ],
)
def test_upload_checks_extension_content_and_type(client, customer, org, name, content, mime):
    from apps.travel.models import CustomerTravelDocument

    grant(client, customer, org)
    response = upload(client, customer, name, content, mime)
    assert "file" in response.context["form"].errors
    assert not CustomerTravelDocument.objects.exists()


def test_document_encryption_consent_and_permissions(client, customer, org):
    from apps.travel.models import CustomerTravelDocument

    client.force_login(org["owner"])
    assert upload(client, customer).status_code == 403
    grant(client, customer, org)
    assert upload(client, customer).status_code == 302
    document = CustomerTravelDocument.objects.get()
    assert PDF not in bytes(document.file_ciphertext)
    assert b"Private-Ref-42" not in bytes(document.reference_ciphertext)
    download = url(customer, "download", document.pk)
    for role, code in [("manager_b", 404), ("sales_a2", 404), ("sales_a", 403), ("manager_a", 403)]:
        client.force_login(org[role])
        assert client.get(download).status_code == code
    org["manager_a"].user_permissions.add(Permission.objects.get(codename="access_travel_documents"))
    client.force_login(org["manager_a"])
    response = client.get(download)
    assert response.content == PDF
    assert response["Content-Disposition"].startswith("attachment;")
    assert "no-store" in response["Cache-Control"]
    assert client.post(url(customer, "consent"), {"action": "revoke"}).status_code == 302
    assert client.get(download).status_code == 403


def test_lead_visibility_does_not_grant_customer_tracking(client, customer, org, travel_pipeline):
    make_lead(customer, travel_pipeline, branch=org["branch_b"], assigned_to=org["sales_b"])
    client.force_login(org["manager_b"])
    assert client.get(reverse("customers:detail", args=[customer.pk])).status_code == 200
    assert client.get(url(customer, "index")).status_code == 404


@pytest.mark.parametrize(("offset", "label"), [(-1, "Expired"), (0, "Expires today"), (30, "Expires soon"), (31, "")])
def test_insurance_expiry_boundaries(client, customer, org, offset, label):
    from apps.travel.models import TravelInsurance

    grant(client, customer, org)
    today = timezone.localdate()
    assert (
        client.post(
            url(customer, "insurance"),
            {
                "provider": "Provider",
                "policy_number": "Policy-42",
                "coverage": "Medical",
                "premium": "25.00",
                "currency": "INR",
                "starts_on": today - timedelta(days=45),
                "expires_on": today + timedelta(days=offset),
                "status": "active",
            },
        ).status_code
        == 302
    )
    policy = TravelInsurance.objects.get()
    assert b"Policy-42" not in bytes(policy.policy_ciphertext)
    assert policy.expiry_notice(today) == label
    if label:
        assert label.encode() in client.get(url(customer, "index")).content


def test_visa_date_validation_and_appointment_reminder(client, customer, org):
    from apps.travel.models import VisaApplication

    grant(client, customer, org)
    today = timezone.localdate()
    data = {
        "applicant": "Guest",
        "passport_number": "P1234567",
        "visa_type": "Tourist",
        "destination": "Japan",
        "submitted_on": today,
        "appointment_on": today + timedelta(days=1),
        "status": "submitted",
    }
    response = client.post(url(customer, "visa"), data | {"expires_on": today - timedelta(days=1)})
    assert "expires_on" in response.context["form"].errors
    assert client.post(url(customer, "visa"), data).status_code == 302
    assert b"P1234567" not in bytes(VisaApplication.objects.get().passport_ciphertext)
    assert b"Appointment soon" in client.get(url(customer, "index")).content


def test_document_request_is_bounded_and_keeps_large_valid_uploads_in_memory(client, customer, org, settings, tmp_path):
    from apps.travel.models import CustomerTravelDocument
    from apps.travel.tracking_security import MAX_FILE_BYTES

    settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 1
    settings.FILE_UPLOAD_TEMP_DIR = str(tmp_path)
    grant(client, customer, org)
    content = PDF + b"x" * (3 * 1024 * 1024)
    assert upload(client, customer, content=content).status_code == 302
    saved = CustomerTravelDocument.objects.get()
    assert client.get(url(customer, "download", saved.pk)).content == content
    assert upload(client, customer, content=PDF + b"x" * (MAX_FILE_BYTES + 1)).context["form"].errors["file"]
    assert upload(client, customer, content=PDF + b"x" * (MAX_FILE_BYTES + 65536)).status_code == 413
    assert CustomerTravelDocument.objects.count() == 1
    assert list(tmp_path.iterdir()) == []


def test_missing_keys_fail_closed_and_csrf_is_enforced(client, customer, org, settings):
    from apps.travel.models import CustomerTravelDocument

    grant(client, customer, org)
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(org["owner"])
    assert upload(strict, customer).status_code == 403
    assert not CustomerTravelDocument.objects.exists()
    assert upload(client, customer).status_code == 302
    saved = CustomerTravelDocument.objects.get()
    settings.CRM_TRAVEL_DATA_KEYS = ""
    assert upload(client, customer).status_code == 503
    assert client.get(url(customer, "download", saved.pk)).status_code == 503
    assert CustomerTravelDocument.objects.count() == 1


def test_reference_only_record_is_audited_and_cannot_be_read_under_another_customer(client, customer, org):
    from apps.audit.models import AuditEvent
    from apps.travel.models import CustomerTravelDocument

    grant(client, customer, org)
    assert client.post(url(customer, "document"), {"kind": "visa", "reference": "Ref-42"}).status_code == 302
    saved = CustomerTravelDocument.objects.get()
    detail = url(customer, "document_detail", saved.pk)
    assert b"Ref-42" in client.get(detail).content
    assert client.get(url(customer, "download", saved.pk)).status_code == 404
    assert AuditEvent.objects.filter(action="travel.document_viewed", target_id=str(saved.pk)).exists()
    assert all("Ref-42" not in str(event.changes) + event.target_label for event in AuditEvent.objects.all())
    other = make_customer("Other guest", "+919800003022", org["branch_a"], org["sales_a"])
    grant(client, other, org)
    assert client.get(url(other, "document_detail", saved.pk)).status_code == 404


def test_reminder_queue_respects_branch_and_consent_and_completion(client, customer, org):
    from apps.travel.models import VisaApplication

    grant(client, customer, org)
    today = timezone.localdate()
    data = {
        "applicant": "Guest",
        "passport_number": "P1234567",
        "visa_type": "Tourist",
        "destination": "Japan",
        "appointment_on": today,
        "status": "draft",
    }
    assert client.post(url(customer, "visa"), data).status_code == 302
    dashboard = reverse("travel:tracking_reminders")
    for role in ("manager_b", "sales_a2"):
        client.force_login(org[role])
        assert b"Appointment today" not in client.get(dashboard).content
    client.force_login(org["sales_a"])
    assert b"Appointment today" in client.get(dashboard).content
    assert client.post(url(customer, "consent"), {"action": "revoke"}).status_code == 403
    visa = VisaApplication.objects.get()
    edit = url(customer, "visa_edit", visa.pk)
    assert client.post(edit, data | {"version": "stale"}).status_code == 409
    assert (
        client.post(
            edit, data | {"version": visa.updated_at.isoformat(), "passport_number": "", "appointment_completed": "on"}
        ).status_code
        == 302
    )
    assert b"Appointment today" not in client.get(dashboard).content
    client.force_login(org["owner"])
    assert client.post(url(customer, "consent"), {"action": "revoke"}).status_code == 302
    assert client.get(edit).status_code == 403


def test_document_expiry_queue_is_document_permission_scoped(client, customer, org):
    today = timezone.localdate()
    grant(client, customer, org)
    assert (
        client.post(
            url(customer, "document"), {"kind": "passport", "reference": "Doc-42", "expires_on": today}
        ).status_code
        == 302
    )
    dashboard = reverse("travel:tracking_reminders")
    assert b"Expires today" in client.get(dashboard, {"group": "Document expiry"}).content
    client.force_login(org["manager_a"])
    response = client.get(dashboard, {"group": "Document expiry"})
    assert b"Expires today" not in response.content
    assert b"Document expiry" not in response.content


def test_duplicate_with_travel_records_stays_with_original_customer(client, customer, org):
    from apps.travel.models import CustomerTravelDocument

    primary = make_customer("Primary guest", customer.phone, org["branch_a"], org["sales_a"])
    grant(client, customer, org)
    assert upload(client, customer).status_code == 302
    response = client.post(
        reverse("customers:merge"),
        {"primary": primary.pk, "duplicate": customer.pk},
        follow=True,
    )
    assert b"has travel tracking records" in response.content
    customer.refresh_from_db()
    assert customer.merged_into_id is None
    assert CustomerTravelDocument.objects.get().customer_id == customer.pk
