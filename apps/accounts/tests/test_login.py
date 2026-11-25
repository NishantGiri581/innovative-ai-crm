import pytest
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.models import LoginAttempt
from apps.audit.models import AuditEvent
from conftest import PASSWORD

LOGIN = reverse("accounts:login")


def _post(client, username, password=PASSWORD, **extra):
    return client.post(LOGIN, {"username": username, "password": password}, **extra)


@pytest.mark.django_db
def test_login_success_redirects_and_audits(client, sales_a):
    response = _post(client, "salesa")
    assert response.status_code == 302 and response.url == reverse("dashboard")
    assert AuditEvent.objects.filter(action="auth.login", target_id=str(sales_a.pk)).exists()


@pytest.mark.django_db
def test_username_is_case_insensitive(client, sales_a):
    assert _post(client, "  SalesA ").status_code == 302


@pytest.mark.django_db
def test_wrong_password_shows_generic_error(client, sales_a):
    response = _post(client, "salesa", "wrong-password")
    assert response.status_code == 200
    assert "Incorrect username or password." in response.content.decode()
    assert LoginAttempt.objects.filter(username="salesa").count() == 1


@pytest.mark.django_db
def test_inactive_user_cannot_log_in(client, sales_a):
    sales_a.is_active = False
    sales_a.save()
    assert _post(client, "salesa").status_code == 200
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
@override_settings(CRM_LOGIN_MAX_FAILURES_PER_USERNAME=3)
def test_lockout_after_repeated_failures_even_with_correct_password(client, sales_a):
    for _ in range(3):
        _post(client, "salesa", "nope-nope-nope")
    response = _post(client, "salesa")
    assert response.status_code == 429
    assert "Too many failed login attempts" in response.content.decode()
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
@override_settings(CRM_LOGIN_MAX_FAILURES_PER_USERNAME=3)
def test_lockout_does_not_block_other_users(client, sales_a, sales_a2):
    for _ in range(3):
        _post(client, "salesa", "nope-nope-nope")
    assert _post(client, "salesa2").status_code == 302


@pytest.mark.django_db
@override_settings(CRM_LOGIN_MAX_FAILURES_PER_USERNAME=100, CRM_LOGIN_MAX_FAILURES_PER_IP=4)
def test_ip_lockout_across_usernames(client, sales_a):
    for name in ["a1", "a2", "a3", "a4"]:
        _post(client, name, "nope-nope-nope")
    assert _post(client, "salesa").status_code == 429


@pytest.mark.django_db
def test_success_clears_failures(client, sales_a):
    _post(client, "salesa", "nope-nope-nope")
    _post(client, "salesa")
    assert not LoginAttempt.objects.filter(username="salesa").exists()


@pytest.mark.django_db
@override_settings(CRM_TRUST_X_FORWARDED_FOR=False)
def test_forwarded_for_ignored_unless_trusted(client, sales_a):
    _post(client, "salesa", "nope-nope-nope", HTTP_X_FORWARDED_FOR="10.9.9.9")
    assert LoginAttempt.objects.get().ip_address == "127.0.0.1"


@pytest.mark.django_db
@override_settings(CRM_TRUST_X_FORWARDED_FOR=True)
def test_forwarded_for_rightmost_used_when_trusted(client, sales_a):
    _post(client, "salesa", "nope-nope-nope", HTTP_X_FORWARDED_FOR="1.1.1.1, 192.168.1.50")
    assert LoginAttempt.objects.get().ip_address == "192.168.1.50"


@pytest.mark.django_db
def test_login_requires_csrf_token(sales_a):
    csrf_client = Client(enforce_csrf_checks=True)
    assert _post(csrf_client, "salesa").status_code == 403


@pytest.mark.django_db
def test_logout_requires_post(client, sales_a):
    client.force_login(sales_a)
    assert client.get(reverse("accounts:logout")).status_code == 405
    assert client.post(reverse("accounts:logout")).status_code == 302
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_login_page_has_no_external_assets(client):
    html = client.get(LOGIN).content.decode()
    assert "http://" not in html and "https://" not in html


@pytest.mark.django_db
@override_settings(CRM_LOGIN_MAX_FAILURES_PER_USERNAME=2)
def test_owner_reset_lifts_lockout(client, org):
    from django.test import Client

    for _ in range(2):
        _post(client, "salesa", "nope-nope-nope")
    assert _post(client, "salesa").status_code == 429
    owner = Client()
    owner.force_login(org["owner"])
    temporary = owner.post(reverse("staff:reset_password", args=[org["sales_a"].pk])).context["temporary"]
    assert _post(Client(), "salesa", temporary).status_code == 302


@pytest.mark.django_db
@override_settings(CRM_LOGIN_MAX_FAILURES_PER_USERNAME=3)
def test_refused_attempts_do_not_extend_lock(client, sales_a):
    for _ in range(3):
        _post(client, "salesa", "nope-nope-nope")
    for _ in range(5):
        assert _post(client, "salesa").status_code == 429
    assert LoginAttempt.objects.filter(username="salesa").count() == 3


@pytest.mark.django_db
@override_settings(CRM_LOGIN_MAX_FAILURES_PER_USERNAME=3)
def test_pending_attempts_count_against_limit(sales_a):
    """Simulates parallel requests: rows inserted by in-flight attempts are counted."""
    from apps.accounts import throttle

    # Three simultaneous attempts have inserted their rows: the third may still check a password...
    for _ in range(3):
        throttle.begin_attempt("salesa", "10.0.0.1")
    assert not throttle.is_locked("salesa", "10.0.0.1", pending=1)
    # ...but a fourth in-flight attempt sees four rows and is refused before any password check.
    throttle.begin_attempt("salesa", "10.0.0.1")
    assert throttle.is_locked("salesa", "10.0.0.1", pending=1)
