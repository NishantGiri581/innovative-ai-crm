import os
import stat
import subprocess
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.leads.models import Lead, Pipeline
from apps.sales.models import Deal, Payment
from apps.sales.selectors import balance_of
from apps.travel.models import TravelBooking


@pytest.fixture
def demo_settings(tmp_path, settings):
    settings.CRM_ALLOW_DEMO_SEED = True
    settings.CRM_DEMO_CREDENTIALS_FILE = tmp_path / "creds"
    return tmp_path / "creds"


def assert_private_credentials(path):
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        return

    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run(
        [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            """
            $ErrorActionPreference = 'Stop'
            $acl = Get-Acl -LiteralPath $env:CRM_TEST_CREDENTIALS_PATH
            $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
            $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]))
            if (-not $acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or
                $rules[0].IdentityReference.Value -ne $sid.Value -or
                $rules[0].AccessControlType -ne 'Allow' -or
                $rules[0].FileSystemRights -ne 'FullControl') { exit 1 }
            """,
        ],
        env={**os.environ, "CRM_TEST_CREDENTIALS_PATH": str(path)},
        check=True,
        capture_output=True,
    )


@pytest.mark.django_db
def test_seed_demo_loads_consistent_data(demo_settings):
    call_command("seed_demo")
    assert Customer.objects.count() == 10 and Lead.objects.count() == 10
    assert set(Pipeline.objects.values_list("preset", flat=True)) == {"travel"}
    assert TravelBooking.objects.filter(status="cancelled").count() == 1
    assert Deal.objects.filter(status="active").count() >= 3
    for deal in Deal.objects.all():
        received, pending = balance_of(deal)
        assert pending >= 0
    assert Payment.objects.filter(deal__status="cancelled").exists()  # cancelled booking keeps its payment
    assert FollowUp.objects.filter(status="pending").count() >= 4
    assert all(p.startswith("+91900000") for p in Customer.objects.values_list("phone", flat=True))
    assert "Username: demo.manager" in demo_settings.read_text()
    assert_private_credentials(demo_settings)


@pytest.mark.django_db
def test_seed_demo_refuses_when_customers_exist(demo_settings, org):
    from conftest import make_customer

    make_customer("Real Customer", "+919812345678", org["branch_a"], org["sales_a"])
    with pytest.raises(CommandError, match="already has customers"):
        call_command("seed_demo")
    assert Customer.objects.count() == 1


@pytest.mark.django_db
@override_settings(DEBUG=False, CRM_ALLOW_DEMO_SEED=False)
def test_seed_demo_disabled_outside_demo_environment(tmp_path, settings):
    settings.CRM_DEMO_CREDENTIALS_FILE = tmp_path / "creds"
    with pytest.raises(CommandError, match="disabled"):
        call_command("seed_demo")
    assert not Customer.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_seed_demo_reset_is_repeatable(demo_settings):
    call_command("seed_demo")
    first = sorted(Customer.objects.values_list("name", flat=True))
    call_command("seed_demo", reset=True, yes=True)
    assert sorted(Customer.objects.values_list("name", flat=True)) == first
    assert Customer.objects.count() == 10
    assert demo_settings.read_text().count("Username: owner") == 1
    assert_private_credentials(demo_settings)


@pytest.mark.django_db
def test_reset_refuses_on_real_data(demo_settings, org):
    from conftest import make_customer

    make_customer("Real Customer", "+919812345678", org["branch_a"], org["sales_a"])
    with pytest.raises(CommandError, match="not demo data"):
        call_command("seed_demo", reset=True, yes=True)
    assert Customer.objects.filter(name="Real Customer").exists()


@pytest.mark.django_db
def test_credentials_not_written_when_seeding_fails(demo_settings, monkeypatch):
    from apps.leads.management.commands import seed_demo

    def boom(self):
        raise RuntimeError("fail mid-way")

    monkeypatch.setattr(seed_demo.Command, "_seed", boom)
    with pytest.raises(RuntimeError):
        call_command("seed_demo")
    assert not list(demo_settings.parent.iterdir())


@pytest.mark.django_db
def test_seed_aborts_when_credentials_cannot_be_secured(demo_settings, monkeypatch):
    from apps.leads.management.commands import seed_demo

    def deny(path):
        assert path.stat().st_size == 0
        raise CommandError("Could not restrict access to the demo credentials file.")

    monkeypatch.setattr(seed_demo, "_restrict_credentials_file", deny)
    with pytest.raises(CommandError, match="Could not restrict access"):
        call_command("seed_demo")
    assert not Customer.objects.exists()
    assert not list(demo_settings.parent.iterdir())
