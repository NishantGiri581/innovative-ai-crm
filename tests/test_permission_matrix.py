"""Role × page permission matrix, enforced on the server.

Expected outcomes:
  200 = allowed, 403 = role not allowed, 404 = record outside the user's scope,
  302 = redirect (e.g. sales staff list -> own profile).
"""

import pytest
from django.urls import reverse

ROLES = ["owner", "manager_a", "sales_a"]

# (name, url builder, method, expected per role: owner, manager_a, sales_a)
MATRIX = [
    ("dashboard", lambda o: reverse("dashboard"), "get", (200, 200, 200)),
    ("staff list", lambda o: reverse("staff:list"), "get", (200, 200, 302)),
    ("staff create form", lambda o: reverse("staff:create"), "get", (200, 200, 403)),
    ("staff create submit", lambda o: reverse("staff:create"), "post", (200, 200, 403)),
    ("own profile", None, "get", (200, 200, 200)),
    ("same-branch sales profile", lambda o: reverse("staff:detail", args=[o["sales_a2"].pk]), "get", (200, 200, 404)),
    ("other-branch sales profile", lambda o: reverse("staff:detail", args=[o["sales_b"].pk]), "get", (200, 404, 404)),
    (
        "other-branch manager profile",
        lambda o: reverse("staff:detail", args=[o["manager_b"].pk]),
        "get",
        (200, 404, 404),
    ),
    ("owner profile", lambda o: reverse("staff:detail", args=[o["owner"].pk]), "get", (200, 404, 404)),
    ("staff edit", lambda o: reverse("staff:update", args=[o["sales_a2"].pk]), "get", (200, 403, 403)),
    ("staff edit submit", lambda o: reverse("staff:update", args=[o["sales_a2"].pk]), "post", (200, 403, 403)),
    ("password reset", lambda o: reverse("staff:reset_password", args=[o["sales_a2"].pk]), "post", (200, 403, 403)),
    ("business settings", lambda o: reverse("organizations:business"), "get", (200, 403, 403)),
    ("branch list", lambda o: reverse("organizations:branch_list"), "get", (200, 200, 200)),
    ("branch create", lambda o: reverse("organizations:branch_create"), "get", (200, 403, 403)),
    ("branch edit", lambda o: reverse("organizations:branch_update", args=[o["branch_a"].pk]), "get", (200, 403, 403)),
    ("audit history", lambda o: reverse("audit:list"), "get", (200, 403, 403)),
]


@pytest.mark.django_db
@pytest.mark.parametrize("name,url_fn,method,expected", MATRIX, ids=[m[0] for m in MATRIX])
@pytest.mark.parametrize("role_index,role", list(enumerate(ROLES)))
def test_permission_matrix(client, org, name, url_fn, method, expected, role_index, role):
    user = org[role]
    client.force_login(user)
    url = url_fn(org) if url_fn else reverse("staff:detail", args=[user.pk])
    response = getattr(client, method)(url, {})
    assert response.status_code == expected[role_index], f"{role} → {name}"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        "dashboard",
        "staff:list",
        "staff:create",
        "organizations:business",
        "organizations:branch_list",
        "audit:list",
        "customers:list",
        "customers:create",
        "customers:duplicates",
        "leads:list",
        "leads:board",
        "leads:pipelines",
        "followups:list",
        "reports:dashboard",
        "reports:export_enquiries",
        "imports:upload",
        "assistant:home",
    ],
)
def test_anonymous_users_are_sent_to_login(client, url):
    response = client.get(reverse(url))
    assert response.status_code == 302
    assert response.url.startswith(reverse("accounts:login"))


@pytest.mark.django_db
def test_deactivated_user_session_stops_working(client, org):
    sales = org["sales_a"]
    client.force_login(sales)
    assert client.get(reverse("dashboard")).status_code == 200
    sales.is_active = False
    sales.save()
    response = client.get(reverse("dashboard"))
    assert response.status_code == 302
    assert response.url.startswith(reverse("accounts:login"))
