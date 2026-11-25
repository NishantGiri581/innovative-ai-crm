"""Shared pytest fixtures: one business, two branches and one user per role/branch."""

import pytest

from apps.accounts.models import User
from apps.organizations.models import Branch, Business

PASSWORD = "Test-pass-2026!"


@pytest.fixture
def business(db):
    return Business.objects.create(name="Demo Mobiles", vertical=Business.Vertical.SHOWROOM)


@pytest.fixture
def branch_a(business):
    return Branch.objects.create(business=business, name="Andheri", code="andheri")


@pytest.fixture
def branch_b(business):
    return Branch.objects.create(business=business, name="Borivali", code="borivali")


def _make(username, role, branches=(), **extra):
    user = User.objects.create_user(
        username=username, password=PASSWORD, role=role, first_name=username.title(), **extra
    )
    if branches:
        user.branches.set(branches)
    return user


@pytest.fixture
def owner(business):
    return _make("owner", User.Role.OWNER)


@pytest.fixture
def manager_a(branch_a):
    return _make("managera", User.Role.MANAGER, [branch_a])


@pytest.fixture
def manager_b(branch_b):
    return _make("managerb", User.Role.MANAGER, [branch_b])


@pytest.fixture
def sales_a(branch_a):
    return _make("salesa", User.Role.SALES, [branch_a])


@pytest.fixture
def sales_a2(branch_a):
    return _make("salesa2", User.Role.SALES, [branch_a])


@pytest.fixture
def sales_b(branch_b):
    return _make("salesb", User.Role.SALES, [branch_b])


@pytest.fixture
def org(owner, manager_a, manager_b, sales_a, sales_a2, sales_b, branch_a, branch_b):
    """The full cast, as a simple namespace-like dict."""
    return {
        "owner": owner,
        "manager_a": manager_a,
        "manager_b": manager_b,
        "sales_a": sales_a,
        "sales_a2": sales_a2,
        "sales_b": sales_b,
        "branch_a": branch_a,
        "branch_b": branch_b,
    }


@pytest.fixture
def login(client):
    def _login(user):
        client.force_login(user)
        return client

    return _login


@pytest.fixture
def showroom(business):
    from apps.leads.services import enable_preset

    return enable_preset("showroom", make_default=True)


@pytest.fixture
def travel_pipeline(business):
    from apps.leads.services import enable_preset

    return enable_preset("travel")


def make_customer(name, phone, branch, assigned_to, **extra):
    from apps.customers.models import Customer

    return Customer.objects.create(
        name=name, phone=phone, branch=branch, assigned_to=assigned_to, created_by=assigned_to, **extra
    )


def make_lead(customer, pipeline, *, branch=None, assigned_to=None, stage_key=None, **extra):
    from apps.leads.models import Lead

    stage = pipeline.stages.get(key=stage_key) if stage_key else pipeline.stages.order_by("position").first()
    assigned_to = assigned_to or customer.assigned_to
    return Lead.objects.create(
        customer=customer,
        pipeline=pipeline,
        stage=stage,
        status=stage.kind,
        branch=branch or customer.branch,
        assigned_to=assigned_to,
        created_by=assigned_to,
        **extra,
    )
