import uuid

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.leads.models import Activity, Lead, Pipeline, Stage
from apps.leads.services import enable_preset
from conftest import make_customer, make_lead


@pytest.fixture
def world(org, other_pipeline):
    c_a = make_customer("Rahul Sharma", "+919876543210", org["branch_a"], org["sales_a"])
    c_b = make_customer("Vikram Rao", "+919822222222", org["branch_b"], org["sales_b"])
    return {
        **org,
        "pipeline": other_pipeline,
        "c_a": c_a,
        "c_b": c_b,
        "lead_a": make_lead(c_a, other_pipeline, requirement="iPhone 16"),
        "lead_a2": make_lead(c_a, other_pipeline, assigned_to=org["sales_a2"], requirement="AirPods"),
        "lead_b": make_lead(c_b, other_pipeline, requirement="Galaxy S25"),
    }


def _create_payload(**overrides):
    data = {
        "source": "walk_in",
        "requirement": "Pixel 9",
        "expected_value": "65000",
        "creation_token": str(uuid.uuid4()),
    }
    data.update(overrides)
    return data


# ---------- create ----------


@pytest.mark.django_db
def test_sales_creates_enquiry_for_own_customer(client, world):
    client.force_login(world["sales_a"])
    url = reverse("leads:create") + f"?customer={world['c_a'].pk}"
    response = client.post(url, _create_payload(branch=world["branch_a"].pk, assigned_to=world["sales_a2"].pk))
    assert response.status_code == 302
    lead = Lead.objects.get(requirement="Pixel 9")
    assert lead.assigned_to == world["sales_a"]  # tampered assignee ignored
    assert lead.stage.key == "new" and lead.status == "open"
    assert lead.activities.filter(kind=Activity.Kind.CREATED).exists()
    assert AuditEvent.objects.filter(action="lead.created", target_id=str(lead.pk)).exists()


@pytest.mark.django_db
def test_cannot_create_enquiry_for_out_of_scope_customer(client, world):
    client.force_login(world["sales_a"])
    url = reverse("leads:create") + f"?customer={world['c_b'].pk}"
    assert client.get(url).status_code == 404
    assert client.post(url, _create_payload(branch=world["branch_a"].pk)).status_code == 404


@pytest.mark.django_db
def test_create_without_customer_redirects_to_lookup(client, world):
    client.force_login(world["sales_a"])
    response = client.get(reverse("leads:create"))
    assert response.status_code == 302 and response.url == reverse("customers:list")


@pytest.mark.django_db
def test_manager_cannot_assign_enquiry_to_other_branch(client, world):
    client.force_login(world["manager_a"])
    url = reverse("leads:create") + f"?customer={world['c_a'].pk}"
    response = client.post(url, _create_payload(branch=world["branch_a"].pk, assigned_to=world["sales_b"].pk))
    assert response.status_code == 200
    assert not Lead.objects.filter(requirement="Pixel 9").exists()


@pytest.mark.django_db
def test_double_submit_creates_one_enquiry(client, world):
    client.force_login(world["sales_a"])
    url = reverse("leads:create") + f"?customer={world['c_a'].pk}"
    payload = _create_payload(branch=world["branch_a"].pk)
    client.post(url, payload)
    client.post(url, payload)
    assert Lead.objects.filter(requirement="Pixel 9").count() == 1


@pytest.mark.django_db
def test_negative_expected_value_rejected(client, world):
    client.force_login(world["sales_a"])
    url = reverse("leads:create") + f"?customer={world['c_a'].pk}"
    response = client.post(url, _create_payload(branch=world["branch_a"].pk, expected_value="-5"))
    assert response.status_code == 200
    assert not Lead.objects.filter(requirement="Pixel 9").exists()


# ---------- scope ----------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role,visible",
    [
        ("owner", {"lead_a", "lead_a2", "lead_b"}),
        ("manager_a", {"lead_a", "lead_a2"}),
        ("manager_b", {"lead_b"}),
        ("sales_a", {"lead_a"}),
        ("sales_a2", {"lead_a2"}),
    ],
)
def test_lead_list_scope(client, world, role, visible):
    client.force_login(world[role])
    page = client.get(reverse("leads:list")).context["page"]
    assert {k for k in ("lead_a", "lead_a2", "lead_b") if world[k] in page.object_list} == visible


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role,key,status",
    [
        ("manager_a", "lead_b", 404),
        ("sales_a", "lead_a2", 404),
        ("sales_a", "lead_b", 404),
        ("manager_b", "lead_a", 404),
    ],
)
def test_out_of_scope_lead_pages_and_actions_404(client, world, role, key, status):
    client.force_login(world[role])
    lead = world[key]
    stage = lead.pipeline.stages.get(key="demo")
    assert client.get(reverse("leads:detail", args=[lead.pk])).status_code == status
    assert client.get(reverse("leads:update", args=[lead.pk])).status_code == status
    assert client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": stage.pk}).status_code == status
    assert client.post(reverse("leads:add_note", args=[lead.pk]), {"body": "x"}).status_code == status
    lead.refresh_from_db()
    assert lead.stage.key == "new"
    assert not lead.activities.filter(kind=Activity.Kind.NOTE).exists()


@pytest.mark.django_db
def test_sales_cannot_reassign(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    response = client.post(
        reverse("leads:reassign", args=[lead.pk]), {"branch": world["branch_a"].pk, "assigned_to": world["sales_a2"].pk}
    )
    assert response.status_code == 404
    lead.refresh_from_db()
    assert lead.assigned_to == world["sales_a"]


@pytest.mark.django_db
def test_sales_sees_customer_of_assigned_enquiry_in_other_branch(client, world):
    # Customer's home branch is B, but the enquiry was taken at branch A by sales_a.
    lead = make_lead(world["c_b"], world["pipeline"], branch=world["branch_a"], assigned_to=world["sales_a"])
    client.force_login(world["sales_a"])
    assert client.get(reverse("customers:detail", args=[world["c_b"].pk])).status_code == 200
    assert client.get(reverse("leads:detail", args=[lead.pk])).status_code == 200
    # The other enquiry of that customer (assigned to sales_b) stays hidden on the profile.
    leads = client.get(reverse("customers:detail", args=[world["c_b"].pk])).context["leads"]
    assert list(leads) == [lead]
    client.force_login(world["manager_a"])
    assert client.get(reverse("customers:detail", args=[world["c_b"].pk])).status_code == 200


@pytest.mark.django_db
def test_customer_visible_via_lead_cannot_be_merged_by_other_branch_manager(client, world):
    make_lead(world["c_b"], world["pipeline"], branch=world["branch_a"], assigned_to=world["sales_a"])
    dup = make_customer("Vikram", "+919822222222", world["branch_a"], world["sales_a"])
    client.force_login(world["manager_a"])
    client.post(reverse("customers:merge"), {"primary": dup.pk, "duplicate": world["c_b"].pk})
    world["c_b"].refresh_from_db()
    assert world["c_b"].merged_into is None


# ---------- stage, notes, reassign ----------


@pytest.mark.django_db
def test_move_stage_records_activity(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    demo = lead.pipeline.stages.get(key="demo")
    client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": demo.pk})
    lead.refresh_from_db()
    assert lead.stage == demo
    act = lead.activities.get(kind=Activity.Kind.STAGE)
    assert act.data == {"from": "New Enquiry", "to": "Product Demo"}


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["won", "lost"])
def test_cannot_move_to_won_or_lost_stage(client, world, key):
    client.force_login(world["owner"])
    lead = world["lead_a"]
    target = lead.pipeline.stages.get(key=key)
    client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": target.pk})
    lead.refresh_from_db()
    assert lead.stage.key == "new" and lead.status == "open"


@pytest.mark.django_db
def test_cannot_move_to_stage_of_other_pipeline(client, world, travel_pipeline):
    client.force_login(world["owner"])
    lead = world["lead_a"]
    other = travel_pipeline.stages.get(key="quote_shared")
    client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": other.pk})
    lead.refresh_from_db()
    assert lead.pipeline == world["pipeline"] and lead.stage.key == "new"


@pytest.mark.django_db
def test_cannot_move_inactive_stage(client, world):
    client.force_login(world["owner"])
    lead = world["lead_a"]
    demo = lead.pipeline.stages.get(key="demo")
    Stage.objects.filter(pk=demo.pk).update(is_active=False)
    client.post(reverse("leads:move_stage", args=[lead.pk]), {"stage": demo.pk})
    lead.refresh_from_db()
    assert lead.stage.key == "new"


@pytest.mark.django_db
def test_add_note_updates_last_activity(client, world):
    client.force_login(world["sales_a"])
    lead = world["lead_a"]
    before = lead.last_activity_at
    client.post(reverse("leads:add_note", args=[lead.pk]), {"body": "  Customer wants EMI  "})
    lead.refresh_from_db()
    note = lead.activities.get(kind=Activity.Kind.NOTE)
    assert note.body == "Customer wants EMI" and note.actor == world["sales_a"]
    assert lead.last_activity_at > before


@pytest.mark.django_db
def test_empty_note_rejected(client, world):
    client.force_login(world["sales_a"])
    client.post(reverse("leads:add_note", args=[world["lead_a"].pk]), {"body": "   "})
    assert not world["lead_a"].activities.filter(kind=Activity.Kind.NOTE).exists()


@pytest.mark.django_db
def test_manager_reassign_changes_access(client, world):
    client.force_login(world["manager_a"])
    lead = world["lead_a"]
    response = client.post(
        reverse("leads:reassign", args=[lead.pk]), {"branch": world["branch_a"].pk, "assigned_to": world["sales_a2"].pk}
    )
    assert response.status_code == 302
    lead.refresh_from_db()
    assert lead.assigned_to == world["sales_a2"]
    assert AuditEvent.objects.filter(action="lead.reassigned", target_id=str(lead.pk)).exists()
    client.force_login(world["sales_a"])
    assert client.get(reverse("leads:detail", args=[lead.pk])).status_code == 404


@pytest.mark.django_db
def test_manager_cannot_reassign_to_other_branch(client, world):
    client.force_login(world["manager_a"])
    lead = world["lead_a"]
    client.post(
        reverse("leads:reassign", args=[lead.pk]), {"branch": world["branch_b"].pk, "assigned_to": world["sales_b"].pk}
    )
    lead.refresh_from_db()
    assert lead.branch == world["branch_a"] and lead.assigned_to == world["sales_a"]


@pytest.mark.django_db
def test_stale_lead_edit_rejected(client, world):
    lead = world["lead_a"]
    version = lead.updated_at.isoformat()
    Lead.objects.filter(pk=lead.pk).update(requirement="Changed elsewhere")
    lead.refresh_from_db()
    lead.save()  # bump updated_at
    client.force_login(world["sales_a"])
    client.post(reverse("leads:update", args=[lead.pk]), {"source": "phone", "requirement": "Mine", "version": version})
    lead.refresh_from_db()
    assert lead.requirement == "Changed elsewhere"


@pytest.mark.django_db
def test_edit_does_not_overwrite_stage(client, world):
    lead = world["lead_a"]
    client.force_login(world["sales_a"])
    version = lead.updated_at.isoformat()
    response = client.post(
        reverse("leads:update", args=[lead.pk]), {"source": "phone", "requirement": "Pixel", "version": version}
    )
    assert response.status_code == 302
    lead.refresh_from_db()
    assert lead.requirement == "Pixel" and lead.source == "phone"
    assert AuditEvent.objects.filter(action="lead.updated").exists()


# ---------- merge moves enquiries ----------


@pytest.mark.django_db
def test_merge_moves_enquiries(client, world):
    dup = make_customer("Rahul S", "+919876543210", world["branch_a"], world["sales_a"])
    dup_lead = make_lead(dup, world["pipeline"])
    client.force_login(world["manager_a"])
    client.post(reverse("customers:merge"), {"primary": world["c_a"].pk, "duplicate": dup.pk})
    dup_lead.refresh_from_db()
    assert dup_lead.customer == world["c_a"]
    assert AuditEvent.objects.filter(action="customer.merged_away", target_id=str(dup.pk)).exists()


# ---------- board and query counts ----------


@pytest.mark.django_db
def test_board_counts_are_scoped(client, world):
    client.force_login(world["manager_a"])
    columns = client.get(reverse("leads:board")).context["columns"]
    new_col = next(c for c in columns if c["stage"].key == "new")
    assert new_col["count"] == 2
    assert all(c["stage"].kind == "open" for c in columns)


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["leads:list", "leads:board"])
def test_lead_pages_query_count_bounded(client, world, url, django_assert_max_num_queries):
    for i in range(30):
        c = make_customer(f"C{i}", f"+9198000000{i:02d}", world["branch_a"], world["sales_a"])
        make_lead(c, world["pipeline"])
    client.force_login(world["owner"])
    with django_assert_max_num_queries(20):
        assert client.get(reverse(url)).status_code == 200


@pytest.mark.django_db
def test_lead_detail_query_count_bounded(client, world, django_assert_max_num_queries):
    lead = world["lead_a"]
    for i in range(20):
        Activity.objects.create(lead=lead, kind=Activity.Kind.NOTE, body=f"n{i}", actor=world["sales_a"])
    client.force_login(world["manager_a"])
    with django_assert_max_num_queries(25):
        assert client.get(reverse("leads:detail", args=[lead.pk])).status_code == 200


# ---------- pipelines (owner) ----------


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["manager_a", "sales_a"])
def test_pipeline_settings_owner_only(client, world, role):
    client.force_login(world[role])
    assert client.get(reverse("leads:pipelines")).status_code == 403
    assert client.post(reverse("leads:pipeline_enable"), {"preset": "travel"}).status_code == 403
    assert not Pipeline.objects.filter(preset="travel").exists()


@pytest.mark.django_db
def test_owner_enables_travel_preset_idempotently(client, world):
    client.force_login(world["owner"])
    client.post(reverse("leads:pipeline_enable"), {"preset": "travel"})
    client.post(reverse("leads:pipeline_enable"), {"preset": "travel"})
    travel = Pipeline.objects.get(preset="travel")
    assert [s.name for s in travel.stages.order_by("position")] == [
        "New Enquiry",
        "Requirements Collected",
        "Quote Shared",
        "Follow-up",
        "Booking Confirmed",
        "Trip Completed",
        "Lost",
    ]
    assert travel.stages.get(key="booking_confirmed").kind == "won"
    assert travel.stages.get(key="lost").kind == "lost"
    assert Pipeline.objects.get(preset="custom").is_default  # the custom pipeline keeps working as default
    assert AuditEvent.objects.filter(action="pipeline.enabled").count() == 2


@pytest.mark.django_db
def test_stage_with_open_leads_cannot_be_switched_off(client, world):
    client.force_login(world["owner"])
    new = world["pipeline"].stages.get(key="new")
    client.post(
        reverse("leads:stage_update", args=[world["pipeline"].pk, new.pk]),
        {f"s{new.pk}-name": "New", f"s{new.pk}-position": "10"},
    )
    new.refresh_from_db()
    assert new.is_active


@pytest.mark.django_db
def test_rename_stage_and_add_stage_before_won(client, world):
    client.force_login(world["owner"])
    p = world["pipeline"]
    demo = p.stages.get(key="demo")
    client.post(
        reverse("leads:stage_update", args=[p.pk, demo.pk]),
        {f"s{demo.pk}-name": "Phone Demo", f"s{demo.pk}-position": "20", f"s{demo.pk}-is_active": "on"},
    )
    demo.refresh_from_db()
    assert demo.name == "Phone Demo" and demo.key == "demo"
    client.post(reverse("leads:stage_add", args=[p.pk]), {"name": "Finance Check"})
    order = [s.name for s in p.stages.order_by("position", "id")]
    assert order.index("Finance Check") < order.index("Sale Closed")


@pytest.mark.django_db
def test_won_stage_cannot_be_switched_off(client, world):
    client.force_login(world["owner"])
    won = world["pipeline"].stages.get(key="won")
    client.post(
        reverse("leads:stage_update", args=[world["pipeline"].pk, won.pk]),
        {f"s{won.pk}-name": "Sold", f"s{won.pk}-position": "50"},
    )
    won.refresh_from_db()
    assert won.is_active


@pytest.mark.django_db
def test_default_pipeline_cannot_be_switched_off(client, world):
    client.force_login(world["owner"])
    client.post(reverse("leads:pipeline_toggle", args=[world["pipeline"].pk]))
    world["pipeline"].refresh_from_db()
    assert world["pipeline"].is_active


@pytest.mark.django_db
def test_enable_preset_function_is_idempotent(business):
    a = enable_preset("travel")
    b = enable_preset("travel")
    assert a.pk == b.pk and a.stages.count() == 7


@pytest.mark.django_db
def test_setup_business_creates_default_pipeline(monkeypatch):
    monkeypatch.setenv("CRM_OWNER_PASSWORD", "Setup-pass-2026!")
    call_command("setup_business", business="Goa Holidays", owner="boss", vertical="travel")
    default = Pipeline.objects.get(is_default=True)
    assert default.preset == "travel"


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["manager_a", "sales_a"])
def test_customer_seen_via_enquiry_cannot_be_edited(client, world, role):
    c_b = world["c_b"]
    make_lead(c_b, world["pipeline"], branch=world["branch_a"], assigned_to=world["sales_a"])
    client.force_login(world[role])
    assert client.get(reverse("customers:detail", args=[c_b.pk])).context["can_edit"] is False
    assert client.get(reverse("customers:update", args=[c_b.pk])).status_code == 404
    payload = {
        "name": "Hijacked",
        "phone": "9800000000",
        "branch": world["branch_a"].pk,
        "assigned_to": world["sales_a"].pk,
        "version": c_b.updated_at.isoformat(),
    }
    assert client.post(reverse("customers:update", args=[c_b.pk]), payload).status_code == 404
    c_b.refresh_from_db()
    assert c_b.name == "Vikram Rao" and c_b.branch == world["branch_b"] and c_b.assigned_to == world["sales_b"]


# ---------- phase 3 review: remaining gaps ----------


@pytest.mark.django_db
@pytest.mark.parametrize("role,key", [("manager_a", "lead_b"), ("sales_a", "lead_a2")])
def test_out_of_scope_reassign_and_edit_posts_404(client, world, role, key):
    client.force_login(world[role])
    lead = world[key]
    if role != "sales_a":
        r = client.post(
            reverse("leads:reassign", args=[lead.pk]),
            {"branch": world["branch_a"].pk, "assigned_to": world["sales_a"].pk},
        )
        assert r.status_code == 404
    r = client.post(
        reverse("leads:update", args=[lead.pk]),
        {"source": "phone", "requirement": "x", "version": lead.updated_at.isoformat()},
    )
    assert r.status_code == 404
    lead.refresh_from_db()
    assert lead.requirement != "x"


@pytest.mark.django_db
def test_last_active_open_stage_cannot_be_switched_off(client, world):
    client.force_login(world["owner"])
    p = world["pipeline"]
    Lead.objects.all().delete()
    open_stages = list(p.stages.filter(kind="open").order_by("position"))
    for s in open_stages[1:]:
        Stage.objects.filter(pk=s.pk).update(is_active=False)
    last = open_stages[0]
    client.post(
        reverse("leads:stage_update", args=[p.pk, last.pk]),
        {f"s{last.pk}-name": last.name, f"s{last.pk}-position": "10"},
    )
    last.refresh_from_db()
    assert last.is_active


@pytest.mark.django_db
@pytest.mark.parametrize("position", ["20", "50", "60"])  # 20 = taken by "demo"; 50/60 = at/after Won
def test_open_stage_position_must_be_unique_and_before_closed(client, world, position):
    client.force_login(world["owner"])
    p = world["pipeline"]
    s = p.stages.get(key="negotiation")
    client.post(
        reverse("leads:stage_update", args=[p.pk, s.pk]),
        {f"s{s.pk}-name": s.name, f"s{s.pk}-position": position, f"s{s.pk}-is_active": "on"},
    )
    s.refresh_from_db()
    assert s.position == 30


@pytest.mark.django_db
def test_closed_stage_position_is_fixed(client, world):
    client.force_login(world["owner"])
    p = world["pipeline"]
    won = p.stages.get(key="won")
    client.post(
        reverse("leads:stage_update", args=[p.pk, won.pk]),
        {f"s{won.pk}-name": "Sold", f"s{won.pk}-position": "5", f"s{won.pk}-is_active": "on"},
    )
    won.refresh_from_db()
    assert won.position == 50 and won.name == "Sale Closed"


@pytest.mark.django_db
def test_cannot_create_enquiry_on_customer_merged_meanwhile(rf, world):
    """create_lead re-checks the customer under a share lock (merge holds an exclusive lock)."""
    from apps.customers.models import Customer
    from apps.leads import services
    from apps.leads.forms import LeadForm

    dup = make_customer("Rahul S", "+919876543210", world["branch_a"], world["sales_a"])
    form = LeadForm(_create_payload(branch=world["branch_a"].pk), user=world["sales_a"], customer=dup)
    assert form.is_valid(), form.errors
    Customer.objects.filter(pk=dup.pk).update(merged_into=world["c_a"])  # merge commits first
    request = rf.post("/")
    request.user = world["sales_a"]
    with pytest.raises(services.LeadActionError, match="merged"):
        services.create_lead(request, form, customer=dup, pipeline=world["pipeline"])
    assert not Lead.objects.filter(customer=dup).exists()
