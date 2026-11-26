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


@pytest.mark.django_db
def test_seed_demo_loads_consistent_data(demo_settings):
    call_command("seed_demo")
    assert Customer.objects.count() == 26 and Lead.objects.count() == 26
    assert set(Pipeline.objects.values_list("preset", flat=True)) == {"showroom", "travel"}
    assert TravelBooking.objects.filter(status="cancelled").count() == 1
    assert Deal.objects.filter(status="active").count() >= 4
    for deal in Deal.objects.all():
        received, pending = balance_of(deal)
        assert pending >= 0
    assert Payment.objects.filter(deal__status="cancelled").exists()  # cancelled booking keeps its payment
    assert FollowUp.objects.filter(status="pending").count() >= 10
    assert all(p.startswith("+91900000") for p in Customer.objects.values_list("phone", flat=True))
    text = demo_settings.read_text()
    assert "Username: demo.manager" in text and oct(demo_settings.stat().st_mode)[-3:] == "600"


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
    assert Customer.objects.count() == 26
    assert demo_settings.read_text().count("Username: owner") == 1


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
    assert not demo_settings.exists()
