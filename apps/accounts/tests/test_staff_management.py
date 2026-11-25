import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.organizations.models import Branch, Business
from conftest import PASSWORD

NEW_PASSWORD = "Fresh-secret-991!"


def _create_payload(**overrides):
    data = {
        "username": "NewSales",
        "first_name": "New",
        "last_name": "Person",
        "phone": "",
        "email": "",
        "role": "sales",
        "password1": "Temp-pass-4455!",
        "password2": "Temp-pass-4455!",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_owner_creates_sales_staff(client, org):
    client.force_login(org["owner"])
    response = client.post(reverse("staff:create"), {**_create_payload(), "branches": [org["branch_a"].pk]})
    assert response.status_code == 302
    member = User.objects.get(username="newsales")
    assert member.role == "sales" and member.must_change_password
    assert list(member.branches.all()) == [org["branch_a"]]
    event = AuditEvent.objects.get(action="staff.created")
    assert event.changes["branches"] == [None, ["andheri"]]
    assert "password" not in str(event.changes).lower()


@pytest.mark.django_db
def test_sales_and_manager_require_branch(client, org):
    client.force_login(org["owner"])
    response = client.post(reverse("staff:create"), _create_payload())
    assert response.status_code == 200
    assert "Select at least one branch" in response.content.decode()


@pytest.mark.django_db
def test_duplicate_username_case_insensitive(client, org):
    client.force_login(org["owner"])
    response = client.post(
        reverse("staff:create"), {**_create_payload(username="SALESA"), "branches": [org["branch_a"].pk]}
    )
    assert "already taken" in response.content.decode()


@pytest.mark.django_db
def test_weak_password_rejected(client, org):
    client.force_login(org["owner"])
    payload = {**_create_payload(password1="12345678", password2="12345678"), "branches": [org["branch_a"].pk]}
    response = client.post(reverse("staff:create"), payload)
    assert response.status_code == 200
    assert not User.objects.filter(username="newsales").exists()


def _update_payload(user, **overrides):
    data = {
        "first_name": user.first_name,
        "last_name": user.last_name,
        "phone": user.phone,
        "email": user.email,
        "role": user.role,
        "branches": [b.pk for b in user.branches.all()],
        "is_active": "on" if user.is_active else "",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_role_change_is_audited(client, org):
    client.force_login(org["owner"])
    sales = org["sales_a"]
    response = client.post(reverse("staff:update", args=[sales.pk]), _update_payload(sales, role="manager"))
    assert response.status_code == 302
    sales.refresh_from_db()
    assert sales.role == "manager"
    event = AuditEvent.objects.get(action="staff.role_changed")
    assert event.changes["role"] == ["sales", "manager"]
    assert event.actor == org["owner"]


@pytest.mark.django_db
def test_branch_change_is_audited(client, org):
    client.force_login(org["owner"])
    sales = org["sales_a"]
    client.post(reverse("staff:update", args=[sales.pk]), _update_payload(sales, branches=[org["branch_b"].pk]))
    event = AuditEvent.objects.get(action="staff.updated")
    assert event.changes["branches"] == [["andheri"], ["borivali"]]


@pytest.mark.django_db
def test_owner_cannot_demote_self(client, org):
    owner = org["owner"]
    client.force_login(owner)
    payload = _update_payload(owner, role="manager", branches=[org["branch_a"].pk])
    response = client.post(reverse("staff:update", args=[owner.pk]), payload)
    assert response.status_code == 200
    owner.refresh_from_db()
    assert owner.role == "owner"


@pytest.mark.django_db
def test_last_owner_cannot_be_removed(client, org):
    second = User.objects.create_user("owner2", password=PASSWORD, role="owner", first_name="Two")
    client.force_login(second)
    # Second owner demotes first owner: allowed because second remains.
    first = org["owner"]
    payload = _update_payload(first, role="manager", branches=[org["branch_a"].pk])
    assert client.post(reverse("staff:update", args=[first.pk]), payload).status_code == 302
    # Now second is the only owner; a re-promoted first cannot remove the last owner either.
    first.refresh_from_db()
    first.role = "owner"
    first.save()
    client.force_login(first)
    payload = _update_payload(second, is_active="")
    assert client.post(reverse("staff:update", args=[second.pk]), payload).status_code == 302
    payload = _update_payload(first, is_active="")
    response = client.post(reverse("staff:update", args=[first.pk]), payload)
    assert response.status_code == 200
    assert User.objects.filter(role="owner", is_active=True).count() == 1


@pytest.mark.django_db
def test_password_reset_forces_change_and_logs_out_old_sessions(client, org):
    from django.test import Client

    sales = org["sales_a"]
    staff_client = Client()
    staff_client.force_login(sales)
    assert staff_client.get(reverse("dashboard")).status_code == 200

    client.force_login(org["owner"])
    response = client.post(reverse("staff:reset_password", args=[sales.pk]))
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    temporary = response.context["temporary"]
    sales.refresh_from_db()
    assert sales.must_change_password and sales.check_password(temporary)

    # Old session is invalid after the password hash changed.
    assert staff_client.get(reverse("dashboard")).status_code == 302

    event = AuditEvent.objects.get(action="staff.password_reset")
    assert temporary not in str(event.changes)

    # New login is forced to the change-password page until changed.
    fresh = Client()
    assert fresh.post(reverse("accounts:login"), {"username": "salesa", "password": temporary}).status_code == 302
    response = fresh.get(reverse("dashboard"))
    assert response.status_code == 302 and response.url == reverse("accounts:password_change")
    response = fresh.post(
        reverse("accounts:password_change"),
        {"old_password": temporary, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
    )
    assert response.status_code == 302
    assert fresh.get(reverse("dashboard")).status_code == 200
    sales.refresh_from_db()
    assert not sales.must_change_password


@pytest.mark.django_db
def test_setup_business_command(monkeypatch):
    monkeypatch.setenv("CRM_OWNER_PASSWORD", "Setup-pass-2026!")
    call_command("setup_business", business="Acme Phones", owner="Boss")
    assert Business.current().name == "Acme Phones"
    assert Branch.objects.get(code="main")
    owner = User.objects.get(username="boss")
    assert owner.role == "owner" and owner.check_password("Setup-pass-2026!")
    with pytest.raises(Exception, match="already exists"):
        call_command("setup_business", business="Again", owner="other")
