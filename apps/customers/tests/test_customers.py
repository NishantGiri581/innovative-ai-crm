import uuid

import pytest
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.customers.models import Customer


def make_customer(name, phone, branch, assigned_to, **extra):
    return Customer.objects.create(
        name=name, phone=phone, branch=branch, assigned_to=assigned_to, created_by=assigned_to, **extra
    )


@pytest.fixture
def customers(org):
    return {
        "a1": make_customer("Rahul Sharma", "+919876543210", org["branch_a"], org["sales_a"]),
        "a2": make_customer("Priya Mehta", "+919811111111", org["branch_a"], org["sales_a2"]),
        "b1": make_customer("Vikram Rao", "+919822222222", org["branch_b"], org["sales_b"]),
    }


def _payload(**overrides):
    data = {
        "name": "Anita Desai",
        "phone": "98200 12345",
        "alt_phone": "",
        "email": "",
        "city": "Mumbai",
        "address": "",
        "notes": "",
        "creation_token": str(uuid.uuid4()),
    }
    data.update(overrides)
    return data


# ---------- Scoping: list, search, detail, edit ----------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role,expected",
    [
        ("owner", {"a1", "a2", "b1"}),
        ("manager_a", {"a1", "a2"}),
        ("manager_b", {"b1"}),
        ("sales_a", {"a1"}),
        ("sales_a2", {"a2"}),
        ("sales_b", {"b1"}),
    ],
)
def test_customer_list_scope(client, org, customers, role, expected):
    client.force_login(org[role])
    page = client.get(reverse("customers:list")).context["page"]
    names = {key for key, c in customers.items() if c in page.object_list}
    assert names == expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role,key,status",
    [
        ("owner", "b1", 200),
        ("manager_a", "a2", 200),
        ("manager_a", "b1", 404),
        ("sales_a", "a1", 200),
        ("sales_a", "a2", 404),
        ("sales_a", "b1", 404),
        ("manager_b", "a1", 404),
    ],
)
def test_customer_detail_and_edit_direct_navigation(client, org, customers, role, key, status):
    client.force_login(org[role])
    pk = customers[key].pk
    assert client.get(reverse("customers:detail", args=[pk])).status_code == status
    assert client.get(reverse("customers:update", args=[pk])).status_code == status
    if status == 404:
        response = client.post(reverse("customers:update", args=[pk]), _payload(name="Hacked"))
        assert response.status_code == 404
        customers[key].refresh_from_db()
        assert customers[key].name != "Hacked"


@pytest.mark.django_db
def test_search_by_phone_formats_and_name(client, org, customers):
    client.force_login(org["owner"])
    for q in ["98765 43210", "+91 98765-43210", "098765 43210", "43210"]:
        page = client.get(reverse("customers:list"), {"q": q}).context["page"]
        assert list(page.object_list) == [customers["a1"]], q
    page = client.get(reverse("customers:list"), {"q": "priya"}).context["page"]
    assert list(page.object_list) == [customers["a2"]]


@pytest.mark.django_db
def test_search_does_not_cross_scope(client, org, customers):
    client.force_login(org["manager_a"])
    response = client.get(reverse("customers:list"), {"q": "Vikram"})
    assert list(response.context["page"].object_list) == []
    response = client.get(reverse("customers:list"), {"q": "98222 22222"})
    assert list(response.context["page"].object_list) == []
    html = response.content.decode()
    # Existence is reported, but no name or details leak.
    assert "already registered" in html
    assert "Vikram" not in html


@pytest.mark.django_db
def test_branch_filter_cannot_widen_scope(client, org, customers):
    client.force_login(org["manager_a"])
    page = client.get(reverse("customers:list"), {"branch": org["branch_b"].pk}).context["page"]
    assert set(page.object_list) == {customers["a1"], customers["a2"]}


@pytest.mark.django_db
def test_customer_list_query_count_is_constant(client, org, django_assert_max_num_queries):
    for i in range(30):
        make_customer(f"C{i}", f"+9198000000{i:02d}", org["branch_a"], org["sales_a"])
    client.force_login(org["owner"])
    with django_assert_max_num_queries(12):
        client.get(reverse("customers:list"))


# ---------- Create ----------


@pytest.mark.django_db
def test_sales_creates_customer_assigned_to_self(client, org):
    client.force_login(org["sales_a"])
    response = client.post(
        reverse("customers:create"),
        _payload(branch=org["branch_a"].pk, assigned_to=org["sales_a2"].pk),  # assignee tampering ignored
    )
    assert response.status_code == 302
    customer = Customer.objects.get(name="Anita Desai")
    assert customer.phone == "+919820012345"
    assert customer.assigned_to == org["sales_a"]
    assert customer.created_by == org["sales_a"]
    assert AuditEvent.objects.filter(action="customer.created", target_id=str(customer.pk)).exists()


@pytest.mark.django_db
def test_sales_cannot_create_in_other_branch(client, org):
    client.force_login(org["sales_a"])
    response = client.post(reverse("customers:create"), _payload(branch=org["branch_b"].pk))
    assert response.status_code == 200
    assert not Customer.objects.exists()


@pytest.mark.django_db
def test_manager_cannot_assign_staff_from_other_branch(client, org):
    client.force_login(org["manager_a"])
    response = client.post(
        reverse("customers:create"), _payload(branch=org["branch_a"].pk, assigned_to=org["sales_b"].pk)
    )
    assert response.status_code == 200
    assert not Customer.objects.exists()


@pytest.mark.django_db
def test_owner_assignee_must_work_in_branch(client, org):
    client.force_login(org["owner"])
    response = client.post(
        reverse("customers:create"), _payload(branch=org["branch_a"].pk, assigned_to=org["sales_b"].pk)
    )
    assert "does not work in" in response.content.decode()
    response = client.post(
        reverse("customers:create"), _payload(branch=org["branch_b"].pk, assigned_to=org["sales_b"].pk)
    )
    assert response.status_code == 302


@pytest.mark.django_db
def test_invalid_phone_shows_error(client, org):
    client.force_login(org["sales_a"])
    response = client.post(reverse("customers:create"), _payload(phone="12345", branch=org["branch_a"].pk))
    assert response.status_code == 200
    assert 'aria-invalid="true"' in response.content.decode()


@pytest.mark.django_db
def test_double_submit_creates_one_customer(client, org):
    client.force_login(org["sales_a"])
    payload = _payload(branch=org["branch_a"].pk)
    first = client.post(reverse("customers:create"), payload)
    second = client.post(reverse("customers:create"), payload)
    assert Customer.objects.count() == 1
    assert first.url == second.url


@pytest.mark.django_db
def test_create_prefills_phone_from_lookup(client, org):
    client.force_login(org["sales_a"])
    response = client.get(reverse("customers:create"), {"phone": "98200 12345"})
    assert response.context["form"].initial["phone"] == "98200 12345"


# ---------- Duplicates ----------


@pytest.mark.django_db
def test_duplicate_phone_requires_confirmation(client, org, customers):
    client.force_login(org["sales_a"])
    payload = _payload(phone="+91 98765 43210", branch=org["branch_a"].pk)
    response = client.post(reverse("customers:create"), payload)
    assert response.status_code == 200
    assert "Possible duplicate" in response.content.decode()
    assert response.context["matches"] == [customers["a1"]]
    assert Customer.objects.count() == 3

    payload["confirm_duplicate"] = "on"
    assert client.post(reverse("customers:create"), payload).status_code == 302
    assert Customer.objects.filter(phone="+919876543210").count() == 2


@pytest.mark.django_db
def test_out_of_scope_duplicate_reported_as_count_only(client, org, customers):
    client.force_login(org["sales_a"])
    response = client.post(reverse("customers:create"), _payload(phone="98222 22222", branch=org["branch_a"].pk))
    assert response.context["matches"] == []
    assert response.context["hidden_matches"] == 1
    assert "Vikram" not in response.content.decode()


@pytest.mark.django_db
def test_alt_phone_counts_as_duplicate(client, org, customers):
    client.force_login(org["owner"])
    payload = _payload(alt_phone="9876543210", branch=org["branch_a"].pk, assigned_to=org["sales_a"].pk)
    response = client.post(reverse("customers:create"), payload)
    assert response.context["matches"] == [customers["a1"]]


@pytest.mark.django_db
def test_duplicate_review_scoped_and_sales_forbidden(client, org, customers):
    make_customer("Rahul S", "+919876543210", org["branch_a"], org["sales_a2"])
    make_customer("Vikram R", "+919822222222", org["branch_b"], org["sales_b"])
    client.force_login(org["manager_a"])
    groups = client.get(reverse("customers:duplicates")).context["groups"]
    assert [g[0] for g in groups] == ["+919876543210"]
    client.force_login(org["owner"])
    groups = client.get(reverse("customers:duplicates")).context["groups"]
    assert {g[0] for g in groups} == {"+919876543210", "+919822222222"}
    client.force_login(org["sales_a"])
    assert client.get(reverse("customers:duplicates")).status_code == 403
    assert client.post(reverse("customers:merge"), {"primary": 1, "duplicate": 2}).status_code == 403


@pytest.mark.django_db
def test_merge_customers(client, org, customers):
    dup = make_customer(
        "Rahul S", "+919876543210", org["branch_a"], org["sales_a2"], email="rahul@example.com", notes="Wants 5G"
    )
    client.force_login(org["manager_a"])
    response = client.post(reverse("customers:merge"), {"primary": customers["a1"].pk, "duplicate": dup.pk})
    assert response.status_code == 302
    primary = customers["a1"]
    primary.refresh_from_db()
    dup.refresh_from_db()
    assert dup.merged_into == primary
    assert primary.email == "rahul@example.com"
    assert "Wants 5G" in primary.notes
    assert AuditEvent.objects.filter(action="customer.merged", target_id=str(primary.pk)).exists()
    # Merged record disappears from lists and redirects to the primary.
    page = client.get(reverse("customers:list")).context["page"]
    assert dup not in page.object_list
    response = client.get(reverse("customers:detail", args=[dup.pk]))
    assert response.status_code == 302 and response.url == reverse("customers:detail", args=[primary.pk])
    # Cannot merge again.
    client.post(reverse("customers:merge"), {"primary": primary.pk, "duplicate": dup.pk})
    assert Customer.objects.filter(merged_into=primary).count() == 1


@pytest.mark.django_db
def test_manager_cannot_merge_across_branches(client, org, customers):
    client.force_login(org["manager_a"])
    client.post(reverse("customers:merge"), {"primary": customers["a1"].pk, "duplicate": customers["b1"].pk})
    customers["b1"].refresh_from_db()
    assert customers["b1"].merged_into is None


@pytest.mark.django_db
def test_cannot_merge_into_self(client, org, customers):
    client.force_login(org["owner"])
    client.post(reverse("customers:merge"), {"primary": customers["a1"].pk, "duplicate": customers["a1"].pk})
    customers["a1"].refresh_from_db()
    assert customers["a1"].merged_into is None


# ---------- Edit ----------


@pytest.mark.django_db
def test_sales_edit_cannot_reassign(client, org, customers):
    client.force_login(org["sales_a"])
    c = customers["a1"]
    payload = _payload(
        name="Rahul K Sharma",
        phone=c.phone,
        assigned_to=org["sales_a2"].pk,
        branch=org["branch_b"].pk,
        version=c.updated_at.isoformat(),
    )
    assert client.post(reverse("customers:update", args=[c.pk]), payload).status_code == 302
    c.refresh_from_db()
    assert c.name == "Rahul K Sharma"
    assert c.assigned_to == org["sales_a"] and c.branch == org["branch_a"]


@pytest.mark.django_db
def test_manager_reassign_is_audited(client, org, customers):
    client.force_login(org["manager_a"])
    c = customers["a1"]
    payload = _payload(
        name=c.name,
        phone=c.phone,
        branch=org["branch_a"].pk,
        assigned_to=org["sales_a2"].pk,
        version=c.updated_at.isoformat(),
    )
    assert client.post(reverse("customers:update", args=[c.pk]), payload).status_code == 302
    event = AuditEvent.objects.get(action="customer.reassigned")
    assert event.changes["assigned_to"] == ["Salesa", "Salesa2"]
    # Sales A lost access immediately; Sales A2 gained it.
    client.force_login(org["sales_a"])
    assert client.get(reverse("customers:detail", args=[c.pk])).status_code == 404
    client.force_login(org["sales_a2"])
    assert client.get(reverse("customers:detail", args=[c.pk])).status_code == 200


@pytest.mark.django_db
def test_editing_phone_to_existing_number_requires_confirmation(client, org, customers):
    client.force_login(org["owner"])
    c = customers["a2"]
    payload = _payload(name=c.name, phone="9876543210", branch=c.branch_id, assigned_to=c.assigned_to_id)
    response = client.post(reverse("customers:update", args=[c.pk]), payload)
    assert response.status_code == 200
    c.refresh_from_db()
    assert c.phone == "+919811111111"


@pytest.mark.django_db
def test_owner_can_assign_customer_to_self(client, org):
    client.force_login(org["owner"])
    response = client.post(
        reverse("customers:create"), _payload(branch=org["branch_b"].pk, assigned_to=org["owner"].pk)
    )
    assert response.status_code == 302
    assert Customer.objects.get().assigned_to == org["owner"]


@pytest.mark.django_db
def test_manager_cannot_assign_to_owner(client, org):
    client.force_login(org["manager_a"])
    response = client.post(
        reverse("customers:create"), _payload(branch=org["branch_a"].pk, assigned_to=org["owner"].pk)
    )
    assert response.status_code == 200
    assert not Customer.objects.exists()


# ---------- Review fixes (phase 3 boundary) ----------


@pytest.mark.django_db
def test_stale_edit_is_rejected(client, org, customers):
    c = customers["a1"]
    old_version = c.updated_at.isoformat()
    c.email = "new@example.com"
    c.save()
    client.force_login(org["sales_a"])
    payload = _payload(name="Old Name", phone=c.phone, version=old_version)
    response = client.post(reverse("customers:update", args=[c.pk]), payload)
    assert response.status_code == 302
    c.refresh_from_db()
    assert c.name == "Rahul Sharma" and c.email == "new@example.com"


@pytest.mark.django_db
def test_edit_after_merge_does_not_resurrect_duplicate(client, org, customers):
    dup = make_customer("Rahul S", "+919876543210", org["branch_a"], org["sales_a"])
    version = dup.updated_at.isoformat()
    client.force_login(org["manager_a"])
    client.post(reverse("customers:merge"), {"primary": customers["a1"].pk, "duplicate": dup.pk})
    client.force_login(org["sales_a"])
    payload = _payload(name="Rahul S", phone=dup.phone, version=version, confirm_duplicate="on")
    client.post(reverse("customers:update", args=[dup.pk]), payload)
    dup.refresh_from_db()
    assert dup.merged_into == customers["a1"]


@pytest.mark.django_db
def test_merge_requires_shared_phone(client, org, customers):
    client.force_login(org["manager_a"])
    client.post(reverse("customers:merge"), {"primary": customers["a1"].pk, "duplicate": customers["a2"].pk})
    customers["a2"].refresh_from_db()
    assert customers["a2"].merged_into is None


@pytest.mark.django_db
def test_merge_get_not_allowed(client, org):
    client.force_login(org["owner"])
    assert client.get(reverse("customers:merge")).status_code == 405


@pytest.mark.django_db
def test_reused_token_with_different_person_is_not_dropped(client, org):
    client.force_login(org["sales_a"])
    payload = _payload(branch=org["branch_a"].pk)
    client.post(reverse("customers:create"), payload)
    second = {**payload, "name": "Brother Desai", "phone": "98200 99999"}
    response = client.post(reverse("customers:create"), second)
    assert response.status_code == 200
    assert "already used" in response.content.decode()
    new_token = response.context["form"].data["creation_token"]
    assert new_token != payload["creation_token"]
    assert client.post(reverse("customers:create"), {**second, "creation_token": new_token}).status_code == 302
    assert Customer.objects.count() == 2


@pytest.mark.django_db
def test_create_page_is_not_cached(client, org):
    client.force_login(org["sales_a"])
    assert "no-store" in client.get(reverse("customers:create"))["Cache-Control"]


@pytest.mark.django_db
def test_hidden_match_count_excludes_visible_records_filtered_out(client, org, customers):
    org["manager_a"].branches.add(org["branch_b"])
    client.force_login(org["manager_a"])
    response = client.get(reverse("customers:list"), {"q": "98222 22222", "branch": org["branch_a"].pk})
    assert response.context["hidden_matches"] == 0


@pytest.mark.django_db
def test_detail_duplicate_notice_hides_out_of_scope_names(client, org, customers):
    make_customer("Secret Person", "+919876543210", org["branch_b"], org["sales_b"])
    client.force_login(org["sales_a"])
    html = client.get(reverse("customers:detail", args=[customers["a1"].pk])).content.decode()
    assert "Secret Person" not in html
    assert "in another branch" in html


@pytest.mark.django_db
def test_history_visible_to_manager_not_sales(client, org, customers):
    client.force_login(org["manager_a"])
    assert client.get(reverse("customers:detail", args=[customers["a1"].pk])).context["history"] is not None
    client.force_login(org["sales_a"])
    assert client.get(reverse("customers:detail", args=[customers["a1"].pk])).context["history"] == []


@pytest.mark.django_db
def test_manager_cannot_move_customer_to_other_branch_on_edit(client, org, customers):
    c = customers["a1"]
    client.force_login(org["manager_a"])
    payload = _payload(
        name=c.name,
        phone=c.phone,
        branch=org["branch_b"].pk,
        assigned_to=org["sales_b"].pk,
        version=c.updated_at.isoformat(),
    )
    assert client.post(reverse("customers:update", args=[c.pk]), payload).status_code == 200
    c.refresh_from_db()
    assert c.branch == org["branch_a"]


@pytest.mark.django_db
def test_merged_into_out_of_scope_redirects_to_list(client, org, customers):
    dup = make_customer("Rahul S", "+919876543210", org["branch_a"], org["sales_a2"])
    client.force_login(org["manager_a"])
    client.post(reverse("customers:merge"), {"primary": customers["a1"].pk, "duplicate": dup.pk})
    # sales_a2 owned the duplicate but cannot see the kept record (assigned to sales_a)
    client.force_login(org["sales_a2"])
    response = client.get(reverse("customers:detail", args=[dup.pk]))
    assert response.status_code == 404 or response.url == reverse("customers:list")


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["manager_a", "sales_a"])
def test_customer_list_query_count_per_role(client, org, role, django_assert_max_num_queries):
    for i in range(30):
        make_customer(f"C{i}", f"+9198000000{i:02d}", org["branch_a"], org["sales_a"])
    client.force_login(org[role])
    with django_assert_max_num_queries(12):
        client.get(reverse("customers:list"))
