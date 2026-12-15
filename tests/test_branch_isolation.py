"""A user must never see another branch's restricted data via lists, search or scoping helpers."""

import pytest
from django.urls import reverse

from apps.accounts.permissions import assignable_staff, scope_records, visible_branches, visible_staff
from apps.audit.models import AuditEvent


@pytest.mark.django_db
def test_manager_staff_list_only_shows_own_branch(client, org):
    client.force_login(org["manager_a"])
    html = client.get(reverse("staff:list")).content.decode()
    assert "salesa" in html and "salesa2" in html
    assert "salesb" not in html
    assert "managerb" not in html


@pytest.mark.django_db
def test_manager_search_cannot_reach_other_branch(client, org):
    client.force_login(org["manager_a"])
    response = client.get(reverse("staff:list"), {"q": "salesb"})
    assert list(response.context["page"]) == []
    assert "No staff found" in response.content.decode()
    response = client.get(reverse("staff:list"), {"q": "sales"})
    assert {u.username for u in response.context["page"]} == {"salesa", "salesa2"}


@pytest.mark.django_db
def test_branch_list_is_scoped(client, org):
    client.force_login(org["sales_b"])
    html = client.get(reverse("organizations:branch_list")).content.decode()
    assert "Borivali" in html
    assert "Andheri" not in html


@pytest.mark.django_db
def test_visible_branches_helper(org):
    assert set(visible_branches(org["owner"])) == {org["branch_a"], org["branch_b"]}
    assert list(visible_branches(org["manager_a"])) == [org["branch_a"]]
    assert list(visible_branches(org["sales_b"])) == [org["branch_b"]]


@pytest.mark.django_db
def test_visible_staff_helper(org):
    assert set(visible_staff(org["manager_a"])) == {org["manager_a"], org["sales_a"], org["sales_a2"]}
    assert list(visible_staff(org["sales_a"])) == [org["sales_a"]]
    assert visible_staff(org["owner"]).count() == 6


@pytest.mark.django_db
def test_assignable_staff_excludes_other_branches_and_owner(org):
    assert set(assignable_staff(org["manager_a"])) == {org["manager_a"], org["sales_a"], org["sales_a2"]}
    assert set(assignable_staff(org["manager_a"], org["branch_a"])) == {
        org["manager_a"],
        org["sales_a"],
        org["sales_a2"],
    }
    assert list(assignable_staff(org["sales_a"])) == [org["sales_a"]]
    assert org["owner"] in assignable_staff(org["owner"])
    assert org["owner"] in assignable_staff(org["owner"], org["branch_b"])
    assert org["owner"] not in assignable_staff(org["manager_a"])


@pytest.mark.django_db
def test_scope_records_by_role(org):
    """scope_records is the shared rule for all branch-owned, assigned CRM records.

    AuditEvent has a branch FK and an actor FK, so it stands in for a CRM record here.
    """
    a1 = AuditEvent.objects.create(action="x", branch=org["branch_a"], actor=org["sales_a"])
    a2 = AuditEvent.objects.create(action="x", branch=org["branch_a"], actor=org["sales_a2"])
    b1 = AuditEvent.objects.create(action="x", branch=org["branch_b"], actor=org["sales_b"])
    qs = AuditEvent.objects.all()

    def scoped(user):
        return set(scope_records(user, qs, assignee_field="actor"))

    assert scoped(org["owner"]) == {a1, a2, b1}
    assert scoped(org["manager_a"]) == {a1, a2}
    assert scoped(org["manager_b"]) == {b1}
    assert scoped(org["sales_a"]) == {a1}
    org["sales_a"].is_active = False
    assert scoped(org["sales_a"]) == set()


@pytest.mark.django_db
def test_sales_cannot_access_old_assignments_after_branch_access_is_removed(org):
    """A stale assignee link must not preserve access to a former branch's records."""
    allowed = AuditEvent.objects.create(action="x", branch=org["branch_a"], actor=org["sales_a"])
    outside = AuditEvent.objects.create(action="x", branch=org["branch_b"], actor=org["sales_a"])

    assert set(scope_records(org["sales_a"], AuditEvent.objects.all(), assignee_field="actor")) == {allowed}
    assert outside not in scope_records(org["sales_a"], AuditEvent.objects.all(), assignee_field="actor")


@pytest.mark.django_db
def test_branch_reassignment_takes_effect_immediately(client, org):
    manager = org["manager_a"]
    client.force_login(manager)
    assert client.get(reverse("staff:detail", args=[org["sales_b"].pk])).status_code == 404
    manager.branches.add(org["branch_b"])
    assert client.get(reverse("staff:detail", args=[org["sales_b"].pk])).status_code == 200


@pytest.mark.django_db
def test_record_scope_q_matches_scope_records(org):
    from apps.accounts.permissions import record_scope_q

    AuditEvent.objects.create(action="x", branch=org["branch_a"], actor=org["sales_a"])
    AuditEvent.objects.create(action="x", branch=org["branch_b"], actor=org["sales_b"])
    # Stale assignment must not grant access outside the salesperson's branch membership.
    AuditEvent.objects.create(action="x", branch=org["branch_b"], actor=org["sales_a"])
    qs = AuditEvent.objects.all()
    inactive = org["sales_a2"]
    inactive.is_active = False
    for user in (org["owner"], org["manager_a"], org["sales_a"], org["sales_b"], inactive):
        a = set(scope_records(user, qs, assignee_field="actor"))
        b = set(qs.filter(record_scope_q(user, assignee_field="actor")))
        assert a == b, user
