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


def _run(**kw):
    opts = {"customers": 40, "branches": 2, "sales": 4, "months": 3, "verbosity": 0}
    opts.update(kw)
    call_command("generate_load_data", **opts)


@pytest.mark.django_db
def test_generator_refuses_a_database_being_set_up(settings, monkeypatch, business):
    """Even with the flag on, an install that already has a business/staff (no customers yet) is never touched."""
    from django.core.management.base import CommandError

    settings.CRM_ALLOW_DEMO_SEED = True
    monkeypatch.setenv("CRM_LOAD_PASSWORD", PASSWORD)
    with pytest.raises(CommandError, match="business, branches or staff"):
        _run()
    assert not User.objects.filter(username__startswith="load.").exists()


@pytest.mark.django_db
def test_generator_requires_a_long_password(settings, monkeypatch):
    from django.core.management.base import CommandError

    settings.CRM_ALLOW_DEMO_SEED = True
    monkeypatch.setenv("CRM_LOAD_PASSWORD", "short")
    with pytest.raises(CommandError, match="10\\+ characters"):
        _run()


@pytest.mark.django_db
def test_generator_restores_auto_timestamps_even_on_failure(settings, monkeypatch):
    from apps.customers.models import Customer
    from apps.leads.management.commands import generate_load_data as gen

    settings.CRM_ALLOW_DEMO_SEED = True
    monkeypatch.setenv("CRM_LOAD_PASSWORD", PASSWORD)

    def boom(self, opts, password_hash):
        raise RuntimeError("fail mid-way")

    monkeypatch.setattr(gen.Command, "_generate", boom)
    with pytest.raises(RuntimeError):
        _run()
    field = Customer._meta.get_field("created_at")
    assert field.auto_now_add is True and Customer._meta.get_field("updated_at").auto_now is True


@pytest.mark.django_db
def test_perf_profile_disabled_on_live_settings(settings):
    from django.core.management.base import CommandError

    settings.DEBUG = False
    settings.CRM_ALLOW_DEMO_SEED = False
    with pytest.raises(CommandError, match="disabled"):
        call_command("perf_profile", runs=1)


@pytest.mark.django_db
def test_perf_profile_runs_on_generated_data(settings, monkeypatch, capsys):
    settings.CRM_ALLOW_DEMO_SEED = True
    settings.SECURE_SSL_REDIRECT = True  # as in prod: pages must be requested over HTTPS
    monkeypatch.setenv("CRM_LOAD_PASSWORD", PASSWORD)
    _run()
    call_command("perf_profile", runs=1)
    out = capsys.readouterr().out
    assert "Business dashboard" in out and "Travel enquiry with booking" in out
    assert out.count("\n") > 30  # every page for every role
