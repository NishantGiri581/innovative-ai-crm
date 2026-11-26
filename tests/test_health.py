import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_healthz_ok_without_login(client):
    r = client.get(reverse("healthz"))
    assert r.status_code == 200 and r.content == b"ok" and "no-cache" in r["Cache-Control"]


@pytest.mark.django_db
def test_healthz_get_only(client):
    assert client.post(reverse("healthz")).status_code == 405
