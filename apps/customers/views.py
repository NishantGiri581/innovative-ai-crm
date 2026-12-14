import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.permissions import (
    assignable_staff,
    is_sales,
    manager_or_owner_required,
    visible_branches,
)
from apps.audit.models import AuditEvent

from . import services
from .forms import CustomerForm, MergeForm, can_reassign
from .phone import search_digits
from .selectors import customers_for, customers_owned_by, phone_matches, search_customers, split_by_scope

PAGE_SIZE = 25


@login_required
def customer_list(request):
    """Customer table and the reception 'find or add' search (name or phone)."""
    user = request.user
    qs = customers_for(user).select_related("branch", "assigned_to")
    q = request.GET.get("q", "").strip()[:100]
    qs = search_customers(qs, q)

    branches = visible_branches(user)
    branch_id = request.GET.get("branch", "")
    if branch_id.isdigit() and branches.filter(pk=branch_id).exists():
        qs = qs.filter(branch_id=branch_id)
    staff = assignable_staff(user) if not is_sales(user) else None
    assignee_id = request.GET.get("assigned", "")
    if staff is not None and assignee_id.isdigit() and staff.filter(pk=assignee_id).exists():
        qs = qs.filter(assigned_to_id=assignee_id)

    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))

    # Phone lookup with no visible match: tell reception whether the number exists elsewhere.
    lookup_phone = search_digits(q) if q else None
    hidden_matches = 0
    if lookup_phone and not page.object_list and len(lookup_phone) >= 10:
        hidden_matches = phone_matches(["+" + lookup_phone]).exclude(pk__in=customers_for(user).values("pk")).count()

    context = {
        "page": page,
        "q": q,
        "branches": branches,
        "branch_id": branch_id,
        "staff": staff,
        "assignee_id": assignee_id,
        "lookup_phone": lookup_phone,
        "hidden_matches": hidden_matches,
    }
    return render(request, "customers/customer_list.html", context)


@login_required
def customer_detail(request, pk):
    customer = get_object_or_404(
        customers_for(request.user, include_merged=True).select_related("branch", "assigned_to", "created_by"), pk=pk
    )
    if customer.is_merged:
        if customers_for(request.user).filter(pk=customer.merged_into_id).exists():
            messages.info(request, f"“{customer.name}” was merged into this customer.")
            return redirect("customers:detail", pk=customer.merged_into_id)
        messages.info(request, "That customer was merged into another record you cannot see. Ask your manager.")
        return redirect("customers:list")

    possible_duplicates, hidden_duplicates = split_by_scope(
        request.user, phone_matches([customer.phone, customer.alt_phone], exclude_pk=customer.pk)
    )
    can_edit = customers_owned_by(request.user).filter(pk=customer.pk).exists()
    history = []
    if can_reassign(request.user) and can_edit:
        history = AuditEvent.objects.filter(target_type="customers.customer", target_id=str(customer.pk))[:20]
    from apps.leads.models import Activity
    from apps.leads.selectors import active_pipelines
    from apps.leads.views import customer_leads

    leads = list(customer_leads(request.user, customer)[:50])
    activity = (
        Activity.objects.filter(lead_id__in=[lead.pk for lead in leads])
        .select_related("actor", "lead__pipeline")
        .order_by("-created_at", "-pk")[:50]
    )
    context = {
        "customer": customer,
        "leads": leads,
        "customer_activity": activity,
        "pipelines": active_pipelines(),
        "possible_duplicates": possible_duplicates,
        "hidden_duplicates": hidden_duplicates,
        "merged_from": customer.merged_from.order_by("-merged_at")[:20],
        "history": history,
        "can_merge": can_reassign(request.user) and can_edit,
        "can_edit": can_edit,
    }
    return render(request, "customers/customer_detail.html", context)


def _render_form(request, form, *, customer=None, matches=None, hidden_matches=0):
    return render(
        request,
        "customers/customer_form.html",
        {"form": form, "customer": customer, "matches": matches or [], "hidden_matches": hidden_matches},
    )


def _duplicate_gate(request, form, exclude_pk=None):
    """If the phone matches existing customers and the user has not confirmed, return a response."""
    matches = phone_matches(form.phones(), exclude_pk=exclude_pk)
    if not matches.exists() or form.cleaned_data.get("confirm_duplicate"):
        return None
    visible, hidden = split_by_scope(request.user, matches)
    form.enable_duplicate_confirmation()
    form.add_error(
        None, "A customer with this phone number already exists. Open the existing record, or confirm below."
    )
    return visible, hidden


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def customer_create(request):
    if request.method == "GET":
        initial = {"creation_token": uuid.uuid4()}
        if request.GET.get("phone"):
            initial["phone"] = request.GET["phone"][:20]
        form = CustomerForm(user=request.user, initial=initial)
        return _render_form(request, form)

    form = CustomerForm(request.POST, user=request.user)
    if not form.is_valid():
        return _render_form(request, form)
    # A repeat of an already-saved submit goes straight to that customer,
    # before the duplicate check (which would otherwise flag the first save).
    already = services.find_by_token(request.user, form.cleaned_data.get("creation_token"))
    if already:
        if already.phone == form.cleaned_data["phone"] and already.name == form.cleaned_data["name"]:
            return redirect("customers:detail", pk=already.pk)
        # Same form reused (e.g. browser Back) for a different person: issue a fresh token.
        data = request.POST.copy()
        data["creation_token"] = str(uuid.uuid4())
        form = CustomerForm(data, user=request.user)
        form.is_valid()
        messages.warning(
            request, f"This form was already used to add “{already.name}”. Check the details below and save again."
        )
        return _render_form(request, form)
    gate = _duplicate_gate(request, form)
    if gate:
        return _render_form(request, form, matches=gate[0], hidden_matches=gate[1])
    customer, created = services.create_customer(request, form)
    if created:
        messages.success(request, f"Customer “{customer.name}” added.")
    return redirect("customers:detail", pk=customer.pk)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def customer_update(request, pk):
    # Editing needs the strict scope: seeing a customer through an enquiry does not allow changing it.
    customer = get_object_or_404(customers_owned_by(request.user), pk=pk)
    before = services.snapshot(customer)
    form = CustomerForm(request.POST or None, instance=customer, user=request.user)
    if request.method == "POST" and form.is_valid():
        gate = None
        if form.cleaned_data["phone"] != before["phone"] or form.cleaned_data["alt_phone"] != before["alt_phone"]:
            gate = _duplicate_gate(request, form, exclude_pk=customer.pk)
        if gate:
            return _render_form(request, form, customer=customer, matches=gate[0], hidden_matches=gate[1])
        try:
            services.update_customer(request, form, customers_owned_by(request.user))
        except services.StaleEditError as exc:
            messages.error(request, str(exc))
            return redirect("customers:detail", pk=customer.pk)
        messages.success(request, "Customer saved.")
        return redirect("customers:detail", pk=customer.pk)
    return _render_form(request, form, customer=customer)


@manager_or_owner_required
def duplicate_review(request):
    scoped = customers_owned_by(request.user)
    repeated = scoped.order_by().values("phone").annotate(n=Count("id")).filter(n__gt=1).values_list("phone", flat=True)
    alt_hits = (
        scoped.order_by()
        .exclude(alt_phone="")
        .filter(alt_phone__in=scoped.order_by().values("phone"))
        .values_list("alt_phone", flat=True)
    )
    phones = repeated.union(alt_hits).order_by("phone")  # UNION de-duplicates; paginated in SQL
    page = Paginator(phones, 20).get_page(request.GET.get("page"))

    groups = []
    if page.object_list:
        page_phones = list(page.object_list)
        members = scoped.filter(Q(phone__in=page_phones) | Q(alt_phone__in=page_phones)).select_related(
            "branch", "assigned_to"
        )
        by_phone = {p: [] for p in page_phones}
        for c in members.order_by("created_at"):
            for p in {c.phone, c.alt_phone} & by_phone.keys():
                by_phone[p].append(c)
        groups = [(p, cs) for p, cs in by_phone.items() if len(cs) > 1]
    return render(request, "customers/duplicate_review.html", {"page": page, "groups": groups})


@manager_or_owner_required
@require_POST
def customer_merge(request):
    form = MergeForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Invalid merge request.")
        return redirect("customers:duplicates")
    try:
        primary = services.merge_customers(
            request, form.cleaned_data["primary"], form.cleaned_data["duplicate"], customers_owned_by(request.user)
        )
    except services.MergeError as exc:
        messages.error(request, str(exc))
        return redirect("customers:duplicates")
    messages.success(request, f"Merged into “{primary.name}”.")
    return redirect("customers:detail", pk=primary.pk)
