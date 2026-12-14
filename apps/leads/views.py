import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.db.models.functions import JSONObject
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.assignment import can_reassign
from apps.accounts.permissions import assignable_staff, is_owner, is_sales, visible_branches
from apps.customers.selectors import customers_for
from apps.followups.forms import ContactForm, OptionalScheduleForm, ScheduleForm
from apps.followups.models import FollowUp
from apps.followups.selectors import pending_for_lead
from apps.integrations import services as integration_services
from apps.integrations.forms import RazorpayPaymentLinkForm
from apps.integrations.models import InboundEvent, Provider
from apps.integrations.providers import razorpay
from apps.sales.forms import CloseLostForm
from apps.sales.views import deal_context
from apps.travel.forms import QuoteForm, TravelEnquiryForm
from apps.travel.models import TravelEnquiry

from . import services
from .forms import BulkReassignForm, LeadEditForm, LeadForm, NoteForm, ReassignForm, StageMoveForm
from .models import Lead, Pipeline
from .selectors import active_pipelines, default_pipeline, leads_for, open_stages, search_leads

PAGE_SIZE = 25
BOARD_CARDS_PER_STAGE = 12


def _pipeline_from_request(request) -> Pipeline:
    pid = request.GET.get("pipeline") or request.POST.get("pipeline")
    if pid and str(pid).isdigit():
        pipeline = active_pipelines().filter(pk=pid).first()
        if pipeline:
            return pipeline
    pipeline = default_pipeline()
    if pipeline is None:
        raise Http404("No active pipeline. Ask the owner to enable one under Pipelines.")
    return pipeline


@login_required
def lead_list(request):
    user = request.user
    if request.method == "POST":
        if not can_reassign(user):
            raise PermissionDenied
        raw_ids = request.POST.getlist("lead_ids")
        ids = list(dict.fromkeys(value for value in raw_ids if value.isdigit()))
        return_to = reverse("leads:list")
        if request.GET:
            return_to += "?" + request.GET.urlencode()
        if not ids or len(ids) > 100 or len(ids) != len(raw_ids):
            messages.error(request, "Select up to 100 enquiries for bulk reassignment.")
            return redirect(return_to)
        selected = list(leads_for(user).filter(pk__in=ids).select_related("branch", "assigned_to"))
        if len(selected) != len(ids):
            messages.error(request, "Some selected enquiries are no longer available in your branches.")
            return redirect(return_to)
        branch_ids = {lead.branch_id for lead in selected}
        if len(branch_ids) != 1:
            messages.error(request, "For bulk reassignment, select enquiries from one branch at a time.")
            return redirect(return_to)
        branch = selected[0].branch
        form = BulkReassignForm(request.POST, user=user, branch=branch)
        if not form.is_valid():
            messages.error(request, "Choose a staff member who can work in this branch.")
            return redirect(return_to)
        with transaction.atomic():
            for lead in selected:
                services.reassign_lead(
                    request,
                    leads_for(user),
                    lead.pk,
                    branch=branch,
                    assigned_to=form.cleaned_data["assigned_to"],
                )
        messages.success(request, f"{len(selected)} enquiries reassigned.")
        return redirect(return_to)

    qs = leads_for(user).select_related("customer", "stage", "pipeline", "branch", "assigned_to", "travel")
    q = request.GET.get("q", "").strip()[:100]
    qs = search_leads(qs, q)

    pipelines = list(active_pipelines())
    pipeline_id = request.GET.get("pipeline", "")
    pipeline = next((p for p in pipelines if str(p.pk) == pipeline_id), None)
    if pipeline:
        qs = qs.filter(pipeline=pipeline)
        stage_id = request.GET.get("stage", "")
        if stage_id.isdigit():
            qs = qs.filter(stage_id=stage_id, pipeline=pipeline)
    status = request.GET.get("status", "open")
    if status in Lead.Status.values:
        qs = qs.filter(status=status)
    source = request.GET.get("source", "")
    if source in Lead.Source.values:
        qs = qs.filter(source=source)
    branches = visible_branches(user)
    branch_id = request.GET.get("branch", "")
    if branch_id.isdigit() and branches.filter(pk=branch_id).exists():
        qs = qs.filter(branch_id=branch_id)
    staff = None if is_sales(user) else assignable_staff(user)
    assignee_id = request.GET.get("assigned", "")
    if staff is not None and assignee_id.isdigit() and staff.filter(pk=assignee_id).exists():
        qs = qs.filter(assigned_to_id=assignee_id)

    quick = request.GET.get("quick", "")
    if quick == "needs_followup":
        pending = FollowUp.objects.filter(lead_id=OuterRef("pk"), status=FollowUp.Status.PENDING)
        qs = qs.annotate(has_pending_followup=Exists(pending)).filter(
            status=Lead.Status.OPEN, has_pending_followup=False
        )
    elif quick == "quotes_waiting":
        qs = qs.filter(status=Lead.Status.OPEN, travel__quoted_amount__isnull=False)

    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))
    selected_branch = branches.filter(pk=branch_id).first() if branch_id.isdigit() else None
    show_travel = any(p.is_travel for p in pipelines)
    bulk_form = BulkReassignForm(user=user, branch=selected_branch) if can_reassign(user) else None
    context = {
        "page": page,
        "q": q,
        "pipelines": pipelines,
        "pipeline": pipeline,
        "stage_id": request.GET.get("stage", ""),
        "status": status,
        "statuses": Lead.Status.choices,
        "source": source,
        "sources": Lead.Source.choices,
        "branches": branches,
        "branch_id": branch_id,
        "staff": staff,
        "assignee_id": assignee_id,
        "show_travel": show_travel,
        "quick": quick,
        "bulk_form": bulk_form,
        "empty_colspan": 6 + bool(show_travel) + bool(bulk_form),
    }
    return render(request, "leads/lead_list.html", context)


@login_required
def pipeline_board(request):
    pipeline = _pipeline_from_request(request)
    scoped = leads_for(request.user).filter(pipeline=pipeline, status=Lead.Status.OPEN)
    counts = dict(scoped.values_list("stage").annotate(n=Count("id")).values_list("stage", "n"))
    columns = []
    for stage in open_stages(pipeline):
        cards = (
            scoped.filter(stage=stage)
            .select_related("customer", "assigned_to", "travel")
            .order_by("-updated_at", "-id")[:BOARD_CARDS_PER_STAGE]  # updated_at moves with every activity
        )
        columns.append({"stage": stage, "count": counts.get(stage.pk, 0), "cards": cards})
    return render(
        request,
        "leads/pipeline_board.html",
        {"pipeline": pipeline, "pipelines": active_pipelines(), "columns": columns},
    )


def _all_valid(*forms) -> bool:
    """Validate every form (not just up to the first invalid one) so all errors are shown together."""
    results = [f.is_valid() for f in forms if f is not None]
    return all(results)


def _lead_forms(pipeline, request, *, user, customer):
    data = request.POST if request.method == "POST" else None
    initial = None if data else {"creation_token": uuid.uuid4()}
    form = LeadForm(data, user=user, customer=customer, initial=initial)
    travel_form = TravelEnquiryForm(data, prefix="travel") if pipeline.is_travel else None
    return form, travel_form, OptionalScheduleForm(data, prefix="fu")


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def lead_create(request):
    customer_id = request.GET.get("customer") or request.POST.get("customer")
    if not customer_id or not str(customer_id).isdigit():
        messages.info(request, "Find or add the customer first, then create the enquiry from their profile.")
        return redirect("customers:list")
    customer = get_object_or_404(customers_for(request.user), pk=customer_id)
    pipeline = _pipeline_from_request(request)
    form, travel_form, followup_form = _lead_forms(pipeline, request, user=request.user, customer=customer)

    if request.method == "POST":
        already = services.find_by_token(request.user, request.POST.get("creation_token"))
        if already and already.customer_id == customer.pk and already.pipeline_id == pipeline.pk:
            return redirect("leads:detail", pk=already.pk)
        if already:
            # Form reused for a different customer/pipeline (e.g. browser Back): issue a fresh token.
            data = request.POST.copy()
            data["creation_token"] = str(uuid.uuid4())
            form = LeadForm(data, user=request.user, customer=customer)
            messages.warning(
                request, "This form was already used for another enquiry. Check the details and save again."
            )
            form.is_valid()
            if travel_form is not None:
                travel_form.is_valid()
        elif _all_valid(form, travel_form, followup_form):
            try:
                lead, created = services.create_lead(
                    request,
                    form,
                    customer=customer,
                    pipeline=pipeline,
                    travel_form=travel_form,
                    followup=followup_form.cleaned_data,
                )
            except services.LeadActionError as exc:
                messages.error(request, str(exc))
            else:
                if created:
                    messages.success(request, "Enquiry created.")
                return redirect("leads:detail", pk=lead.pk)

    context = {
        "form": form,
        "travel_form": travel_form,
        "followup_form": followup_form,
        "customer": customer,
        "pipeline": pipeline,
        "pipelines": active_pipelines(),
    }
    return render(request, "leads/lead_form.html", context)


def _get_lead(request, pk, *, include_attribution=False):
    leads = leads_for(request.user).select_related(
        "customer",
        "stage",
        "pipeline",
        "branch",
        "assigned_to",
        "created_by",
        "travel",
        "deal",
        "deal__booking",
        "deal__closed_by",
        "deal__cancelled_by",
        "travel_cancellation",
        "travel_invoice",
    )
    if include_attribution:
        attribution = (
            InboundEvent.objects.filter(lead=OuterRef("pk"))
            .exclude(attribution={})
            .order_by("-received_at", "-pk")
            .annotate(entry=JSONObject(provider="provider", attribution="attribution", received_at="received_at"))
            .values("entry")[:10]
        )
        leads = leads.annotate(inbound_attributions=ArraySubquery(attribution))
    return get_object_or_404(leads, pk=pk)


@login_required
def lead_detail(request, pk):
    lead = _get_lead(request, pk, include_attribution=True)
    travel = getattr(lead, "travel", None) if lead.pipeline.is_travel else None
    booking = getattr(getattr(lead, "deal", None), "booking", None) if lead.pipeline.is_travel else None
    activities = lead.activities.select_related("actor")[:50]
    pending_followup = pending_for_lead(lead)
    deal_data = deal_context(request, lead)
    deal = deal_data.get("deal")
    payment_link_form = None
    payment_link_tasks = []
    if deal is not None:
        payment_link_tasks = integration_services.razorpay_payment_links_for_deal(deal)[:5]
        if razorpay.is_configured() and deal.is_active and deal_data["available_after_link_reservations"] > 0:
            payment_link_form = RazorpayPaymentLinkForm(
                initial={"amount": deal_data["available_after_link_reservations"]}
            )
    context = {
        "lead": lead,
        "travel": travel,
        "activities": activities,
        "inbound_attributions": [
            {
                "provider": Provider(entry["provider"]).label,
                "attribution": entry["attribution"],
                "received_at": parse_datetime(entry["received_at"]),
            }
            for entry in lead.inbound_attributions
        ],
        "stage_form": StageMoveForm(lead=lead) if lead.is_open else None,
        "note_form": NoteForm(),
        "reassign_form": ReassignForm.for_lead(lead, user=request.user) if can_reassign(request.user) else None,
        "quote_form": QuoteForm(
            lead_created=lead.created_at,
            initial={
                "quoted_amount": travel.quoted_amount,
                "quote_currency": travel.quote_currency,
            }
            if travel and travel.has_quote
            else None,
        )
        if travel and lead.is_open
        else None,
        "stages": list(lead.pipeline.stages.filter(is_active=True)),
        "pending_followup": pending_followup,
        "schedule_form": ScheduleForm(lead=lead) if lead.is_open else None,
        "contact_form": ContactForm(allow_next=lead.is_open, pending=pending_followup, lead=lead),
        "lost_form": CloseLostForm(lead=lead) if lead.is_open else None,
        "can_manage": can_reassign(request.user),
        "is_owner": is_owner(request.user),
        "itinerary_revisions": lead.itinerary_revisions.select_related("created_by").prefetch_related("days").all(),
        "quotations": (
            lead.quotations.prefetch_related("cost_lines", "cost_lines__supplier").all()
            if lead.pipeline.is_travel
            else []
        ),
        "today": timezone.localdate(),
        "booking": booking,
        "travel_cancellation": getattr(lead, "travel_cancellation", None),
        "travel_invoice": getattr(lead, "travel_invoice", None),
        "can_issue_invoice": can_reassign(request.user)
        and (lead.is_open or (booking is not None and booking.status != "cancelled" and deal.is_active)),
        "travel_read_only": (
            lead.status == Lead.Status.LOST
            or (deal is not None and not deal.is_active)
            or (booking is not None and booking.status != "confirmed")
        ),
        "hotel_reservations": booking.hotel_reservations.all() if booking else (),
        "manual_travel_services": lead.manual_travel_services.select_related(
            "itinerary_day__revision", "package__destination"
        )
        if lead.pipeline.is_travel
        else (),
        "payment_link_form": payment_link_form,
        "payment_link_tasks": payment_link_tasks,
        **deal_data,
    }
    return render(request, "leads/lead_detail.html", context)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def lead_update(request, pk):
    """Edit rule: open enquiries — anyone in scope. Closed (won/lost) — owner/manager only, and a won
    enquiry's money and trip fields are locked (the deal/booking is the source of truth)."""
    lead = _get_lead(request, pk)
    if not lead.is_open and not can_reassign(request.user):
        messages.error(request, "Closed enquiries can only be edited by an owner or manager.")
        return redirect("leads:detail", pk=pk)
    data = request.POST if request.method == "POST" else None
    form = LeadEditForm(data, instance=lead)
    travel_form = None
    if lead.status == Lead.Status.WON:
        del form.fields["expected_value"]
    elif lead.pipeline.is_travel:
        travel_instance = getattr(lead, "travel", None) or TravelEnquiry(lead=lead)
        travel_form = TravelEnquiryForm(data, instance=travel_instance, prefix="travel")
    if request.method == "POST" and form.is_valid() and (travel_form is None or travel_form.is_valid()):
        try:
            services.update_lead(request, leads_for(request.user), form, travel_form)
        except services.LeadActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Enquiry saved.")
        return redirect("leads:detail", pk=lead.pk)
    return render(request, "leads/lead_edit.html", {"lead": lead, "form": form, "travel_form": travel_form})


def _action_redirect(request, pk, func):
    try:
        func()
    except services.LeadActionError as exc:
        messages.error(request, str(exc))
    return redirect("leads:detail", pk=pk)


@login_required
@require_POST
def lead_move_stage(request, pk):
    lead = _get_lead(request, pk)
    form = StageMoveForm(request.POST, lead=lead)
    if not form.is_valid():
        messages.error(request, "Choose an open stage from this enquiry's pipeline.")
        return redirect("leads:detail", pk=pk)
    return _action_redirect(
        request, pk, lambda: services.move_stage(request, leads_for(request.user), pk, form.cleaned_data["stage"].pk)
    )


@login_required
@require_POST
def lead_add_note(request, pk):
    _get_lead(request, pk)
    form = NoteForm(request.POST)
    if not form.is_valid():
        messages.error(request, "; ".join(form.errors["body"]))
        return redirect("leads:detail", pk=pk)
    return _action_redirect(
        request, pk, lambda: services.add_note(request, leads_for(request.user), pk, form.cleaned_data["body"])
    )


@login_required
@require_POST
def lead_reassign(request, pk):
    if not can_reassign(request.user):
        raise Http404
    lead = _get_lead(request, pk)
    form = ReassignForm.for_lead(lead, user=request.user, data=request.POST)
    if not form.is_valid():
        errors = [e for errs in form.errors.values() for e in errs]
        messages.error(request, " ".join(errors))
        return redirect("leads:detail", pk=pk)
    return _action_redirect(
        request,
        pk,
        lambda: services.reassign_lead(
            request,
            leads_for(request.user),
            pk,
            branch=form.cleaned_data["branch"],
            assigned_to=form.cleaned_data["assigned_to"],
        ),
    )


@login_required
@require_POST
def lead_record_quote(request, pk):
    from apps.travel.services import record_quote

    lead = _get_lead(request, pk)
    form = QuoteForm(request.POST, lead_created=lead.created_at)
    if not form.is_valid():
        errors = [e for errs in form.errors.values() for e in errs]
        messages.error(request, " ".join(errors))
        return redirect("leads:detail", pk=pk)
    cd = form.cleaned_data

    def do():
        record_quote(
            request,
            leads_for(request.user),
            pk,
            amount=cd["quoted_amount"],
            currency=cd["quote_currency"],
            shared_on=cd["quote_shared_on"],
        )
        messages.success(request, "Quote recorded.")

    return _action_redirect(request, pk, do)


def customer_leads(user, customer):
    """Scoped enquiries for a customer profile."""
    return (
        leads_for(user)
        .filter(customer=customer)
        .select_related("stage", "pipeline", "assigned_to", "branch", "travel")
        .order_by("-created_at")
    )
