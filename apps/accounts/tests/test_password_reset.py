import pytest
from django.urls import reverse

from apps.accounts.models import PasswordResetCode

REQUEST_URL = reverse("accounts:password_reset_request")
VERIFY_URL = reverse("accounts:password_reset_verify")


@pytest.mark.django_db
def test_request_issues_code_and_redirects_to_verify(client, sales_a):
    response = client.post(REQUEST_URL, {"username": "salesa"})
    assert response.status_code == 302 and response.url == VERIFY_URL
    assert PasswordResetCode.objects.filter(user=sales_a, used_at__isnull=True).exists()


@pytest.mark.django_db
def test_unknown_username_gives_same_generic_response(client):
    response = client.post(REQUEST_URL, {"username": "nobody"})
    assert response.status_code == 200
    assert "If that username exists" in response.content.decode()


@pytest.mark.django_db
def test_verify_without_request_redirects_back(client):
    response = client.get(VERIFY_URL)
    assert response.status_code == 302 and response.url == REQUEST_URL


@pytest.mark.django_db
def test_correct_code_resets_password_and_logs_in_works(client, sales_a):
    client.post(REQUEST_URL, {"username": "salesa"})
    code = PasswordResetCode.objects.get(user=sales_a, used_at__isnull=True)
    response = client.post(
        VERIFY_URL, {"code": code.code, "new_password1": "Str0ng-Pass!9", "new_password2": "Str0ng-Pass!9"}
    )
    assert response.status_code == 302 and response.url == reverse("accounts:login")
    sales_a.refresh_from_db()
    assert sales_a.check_password("Str0ng-Pass!9")
    code.refresh_from_db()
    assert code.used_at is not None


@pytest.mark.django_db
def test_wrong_code_is_rejected_and_counts_as_attempt(client, sales_a):
    client.post(REQUEST_URL, {"username": "salesa"})
    code = PasswordResetCode.objects.get(user=sales_a, used_at__isnull=True)
    response = client.post(
        VERIFY_URL, {"code": "000000", "new_password1": "Str0ng-Pass!9", "new_password2": "Str0ng-Pass!9"}
    )
    assert response.status_code == 200
    assert "incorrect or has expired" in response.content.decode()
    code.refresh_from_db()
    assert code.attempts == 1
    assert sales_a.check_password("Str0ng-Pass!9") is False


@pytest.mark.django_db
def test_requesting_again_invalidates_previous_code(client, sales_a):
    client.post(REQUEST_URL, {"username": "salesa"})
    first = PasswordResetCode.objects.get(user=sales_a, used_at__isnull=True)
    client.post(REQUEST_URL, {"username": "salesa"})
    first.refresh_from_db()
    assert first.is_usable is False
