from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from apps.accounts.permissions import assignable_staff, is_sales, visible_branches
from apps.leads.selectors import leads_for
from apps.leads.services import LeadActionError

from . import services
from .forms import ContactForm, ScheduleForm
from .selectors import BUCKETS, bucket_counts, bucket_filter, followups_for

PAGE_SIZE = 25
TAB_LABELS = {"overdue": "Overdue", "today": "Due today", "upcoming": "Next 7 days", "done": "Done today"}


@login_required
def followup_list(request):
    user = request.user
    tab = request.GET.get("tab", "today")
    if tab not in BUCKETS:
        tab = "today"
    qs = followups_for(user)
    branches = visible_branches(user)
    branch_id = request.GET.get("branch", "")
    if branch_id.isdigit() and branches.filter(pk=branch_id).exists():
        qs = qs.filter(branch_id=branch_id)
    staff = None if is_sales(user) else assignable_staff(user)
    assignee_id = request.GET.get("assigned", "")
    if staff is not None and assignee_id.isdigit() and staff.filter(pk=assignee_id).exists():
        qs = qs.filter(assigned_to_id=assignee_id)

    counts = bucket_counts(qs)
    items = qs.filter(bucket_filter(tab)).select_related(
        "lead__customer", "lead__stage", "lead__pipeline", "lead__travel", "assigned_to", "branch"
    )
    items = items.order_by("-completed_at") if tab == "done" else items.order_by("due_at", "id")
    page = Paginator(items, PAGE_SIZE).get_page(request.GET.get("page"))
    tabs = [(key, TAB_LABELS[key], counts[key]) for key in BUCKETS]
    context = {
        "page": page,
        "tab": tab,
        "tabs": tabs,
        "branches": branches,
        "branch_id": branch_id,
        "staff": staff,
        "assignee_id": assignee_id,
    }
    return render(request, "followups/followup_list.html", context)


def _back(request, lead_pk):
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(nxt)
    return redirect("leads:detail", pk=lead_pk)


def _errors(form):
    return " ".join(
        f"{form.fields[f].label if f in form.fields else ''}: {e}".lstrip(": ")
        for f, errs in form.errors.items()
        for e in errs
    )


@login_required
@require_POST
def schedule(request, lead_pk):
    get_object_or_404(leads_for(request.user), pk=lead_pk)
    form = ScheduleForm(request.POST)
    if not form.is_valid():
        messages.error(request, _errors(form))
        return _back(request, lead_pk)
    cd = form.cleaned_data
    try:
        services.schedule_followup(
            request,
            leads_for(request.user),
            lead_pk,
            due_at=cd["due_at"],
            channel=cd["channel"],
            purpose=cd["purpose"],
            expected_version=cd.get("lead_version") or None,
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Follow-up scheduled.")
    return _back(request, lead_pk)


@login_required
@require_POST
def record_contact(request, lead_pk):
    get_object_or_404(leads_for(request.user), pk=lead_pk)
    form = ContactForm(request.POST)
    if not form.is_valid():
        messages.error(request, _errors(form))
        return _back(request, lead_pk)
    cd = form.cleaned_data
    try:
        new = services.record_contact(
            request,
            leads_for(request.user),
            lead_pk,
            channel=cd["channel"],
            outcome=cd["outcome"],
            notes=cd["notes"],
            next_due_at=cd.get("next_due_at"),
            next_channel=cd.get("next_channel", "call"),
            expected_pending=cd.get("pending_id") or None,
            expected_version=cd.get("lead_version") or None,
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Saved." + (" Next follow-up scheduled." if new else ""))
    return _back(request, lead_pk)


@login_required
@require_POST
def mark_done(request, lead_pk, followup_pk):
    scoped = leads_for(request.user)
    get_object_or_404(scoped, pk=lead_pk)
    try:
        services.mark_done(request, scoped, lead_pk, followup_pk, request.POST.get("lead_version", ""))
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Follow-up marked done.", extra_tags="followup-toast")
    return _back(request, lead_pk)


@login_required
@require_POST
def cancel(request, lead_pk):
    get_object_or_404(leads_for(request.user), pk=lead_pk)
    try:
        services.cancel_followup(
            request,
            leads_for(request.user),
            lead_pk,
            request.POST.get("reason", "")[:200],
            expected_version=request.POST.get("lead_version") or None,
        )
    except LeadActionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Follow-up cancelled.")
    return _back(request, lead_pk)
