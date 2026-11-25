import pytest
from django.db import IntegrityError

from apps.audit.services import record_event
from apps.organizations.models import Business


@pytest.mark.django_db
def test_sensitive_keys_are_never_stored(owner):
    event = record_event(None, "x", actor=owner, changes={"password": ["a", "b"], "role": ["sales", "owner"]})
    assert "password" not in event.changes
    assert event.changes["role"] == ["sales", "owner"]


@pytest.mark.django_db
def test_business_is_singleton(business):
    with pytest.raises(IntegrityError):
        Business.objects.create(id=2, name="Second")
