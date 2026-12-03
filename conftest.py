"""Shared pytest fixtures: one business, two branches and one user per role/branch."""

import pytest

from apps.accounts.models import User
from apps.organizations.models import Branch, Business

PASSWORD = "Test-pass-2026!"


@pytest.fixture
def business(db):
    return Business.objects.create(name="Demo Holidays", vertical=Business.Vertical.TRAVEL)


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
def other_pipeline(business):
    """A second, generic (non-travel) pipeline, to prove travel-only code paths don't break ordinary ones."""
    from apps.leads.models import Pipeline, Stage
    from apps.leads.services import set_default_pipeline

    pipeline = Pipeline.objects.create(name="General sales", preset=Pipeline.Preset.CUSTOM)
    Stage.objects.bulk_create(
        [
            Stage(pipeline=pipeline, key="new", name="New Enquiry", kind=Stage.Kind.OPEN, position=10),
            Stage(pipeline=pipeline, key="demo", name="Product Demo", kind=Stage.Kind.OPEN, position=20),
            Stage(pipeline=pipeline, key="negotiation", name="Negotiation", kind=Stage.Kind.OPEN, position=30),
            Stage(pipeline=pipeline, key="follow_up", name="Follow-up", kind=Stage.Kind.OPEN, position=40),
            Stage(pipeline=pipeline, key="won", name="Sale Closed", kind=Stage.Kind.WON, position=50),
            Stage(pipeline=pipeline, key="lost", name="Lost", kind=Stage.Kind.LOST, position=60),
        ]
    )
    set_default_pipeline(pipeline)
    return pipeline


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
