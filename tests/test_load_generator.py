"""generate_load_data options that need an empty database (kept apart from the module-scoped load data)."""

import io

import pytest
from django.core.management import call_command

from apps.accounts.models import User

PASSWORD = "Load-test-pass-2026"


@pytest.mark.django_db
def test_generator_reads_password_from_stdin(settings, monkeypatch):
    """manage.sh runs commands with a clean environment, so installs pass the password on stdin."""
    settings.CRM_ALLOW_DEMO_SEED = True
    monkeypatch.delenv("CRM_LOAD_PASSWORD", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    call_command("generate_load_data", customers=5, branches=1, sales=1, months=1, password_stdin=True, verbosity=0)
    assert User.objects.get(username="load.sales001").check_password(PASSWORD)
