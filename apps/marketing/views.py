"""Permission-scoped marketing and local workflow screens."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.permissions import is_manager, is_owner, manager_or_owner_required, owner_required, visible_branches
from apps.audit.services import record_event
from apps.customers.selectors import customers_owned_by
from apps.leads.selectors import leads_for

from . import services, workflows
from .forms import (
    AttributionForm,
    CampaignForm,
    ConsentForm,
    DraftApprovalForm,
    DraftForm,
    PolicyForm,
    SegmentationForm,
)
from .models import Attribution, Campaign, CampaignDraft, Consent, Escalation, LeadScore, WorkflowPolicy


def _scope(user):
    return Campaign.objects.filter(branch__in=visible_branches(user)).select_related("branch")


@never_cache
@manager_or_owner_required
@require_GET
def index(request):
    branches = visible_branches(request.user)
    campaigns = Paginator(_scope(request.user), 30).get_page(request.GET.get("page"))
    return render(
        request,
        "marketing/index.html",
        {
            "campaigns": campaigns,
            "escalations": Escalation.objects.filter(
                branch__in=branches,
                branch_id=F("lead__branch_id"),
                resolved_at__isnull=True,
            )
            .select_related("lead__customer", "branch", "recipient")
            .order_by("deadline")[:30],
            "branches": branches.filter(is_active=True),
            "referrals": Attribution.objects.filter(
                branch__in=branches,
                branch_id=F("lead__branch_id"),
            )
            .exclude(referral="")
            .values("branch__name", "referral")
            .annotate(
                enquiries=Count("pk"),
            )
            .order_by("-enquiries", "referral")[:30],
        },
    )


@never_cache
@owner_required
@require_http_methods(["GET", "POST"])
def campaign_edit(request, pk=None):
    campaign = get_object_or_404(_scope(request.user), pk=pk) if pk else Campaign()
    before = {"name": campaign.name, "cost": str(campaign.cost)}
    form = CampaignForm(request.POST if request.method == "POST" else None, instance=campaign)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                campaign = form.save()
                record_event(
                    request,
                    "marketing.campaign_saved",
                    target=campaign,
                    branch=campaign.branch,
                    changes={"before": before, "after": {"name": campaign.name, "cost": str(campaign.cost)}},
                )
        except IntegrityError:
            form.add_error("code", "That campaign code is already used in this branch.")
        else:
            return redirect("marketing:campaign", pk=campaign.pk)
    return render(
        request, "marketing/form.html", {"form": form, "title": "Campaign"}, status=400 if form.is_bound else 200
    )


@never_cache
@manager_or_owner_required
@require_GET
def campaign_detail(request, pk):
    campaign = get_object_or_404(_scope(request.user), pk=pk)
    filters = SegmentationForm({"channel": "email", **request.GET.dict()})
    audience = None
    if filters.is_valid():
        recipients = services.campaign_audience(campaign, request.user, **filters.cleaned_data)
        audience = Paginator(recipients, 50).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "marketing/campaign.html",
        {
            "campaign": campaign,
            "stats": services.campaign_stats(campaign),
            "filters": filters,
            "audience": audience,
            "filter_query": query.urlencode(),
            "drafts": campaign.drafts.select_related("created_by", "approved_by").order_by("-id")[:20],
            "assistant_enabled": settings.CRM_MARKETING_ASSISTANT_ENABLED,
            "draft_form": DraftForm(),
        },
        status=200 if filters.is_valid() else 400,
    )


@never_cache
@manager_or_owner_required
@require_POST
@sensitive_post_parameters()
@transaction.atomic
def draft_create(request, pk):
    campaign = get_object_or_404(_scope(request.user), pk=pk)
    if request.POST.get("mode") == "suggest":
        if not settings.CRM_MARKETING_ASSISTANT_ENABLED:
            raise Http404
        text = services.suggest_draft(campaign)
    else:
        form = DraftForm(request.POST)
        if not form.is_valid():
            return render(request, "marketing/form.html", {"form": form, "title": "Campaign draft"}, status=400)
        text = form.cleaned_data["text"]
    draft = CampaignDraft.objects.create(campaign=campaign, text=text, created_by=request.user)
    record_event(request, "marketing.draft_created", target=draft, branch=campaign.branch)
    return redirect("marketing:campaign", pk=pk)


@never_cache
@owner_required
@require_POST
@transaction.atomic
def draft_approve(request, pk, draft_id):
    campaign = get_object_or_404(_scope(request.user), pk=pk)
    draft = get_object_or_404(CampaignDraft.objects.select_for_update(), pk=draft_id, campaign=campaign)
    form = DraftApprovalForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Review the draft and explicitly approve its wording.")
        return redirect("marketing:campaign", pk=pk)
    if not draft.approved_at:
        draft.approved_by = request.user
        draft.approved_at = timezone.now()
        draft.save(update_fields=["approved_by", "approved_at"])
        record_event(request, "marketing.draft_approved", target=draft, branch=campaign.branch)
    return redirect("marketing:campaign", pk=pk)


@never_cache
@owner_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def policy(request, pk):
    branches = visible_branches(request.user)
    policies = WorkflowPolicy.objects.all()
    if request.method == "POST":
        branches = branches.select_for_update(no_key=True)
        policies = policies.select_for_update()
    branch = get_object_or_404(branches, pk=pk, is_active=True)
    current = policies.filter(branch=branch).first() or WorkflowPolicy(branch=branch)
    before = {"enabled": current.enabled, "first_response_minutes": current.first_response_minutes}
    form = PolicyForm(request.POST if request.method == "POST" else None, instance=current)
    if request.method == "POST" and form.is_valid():
        current = form.save()
        record_event(
            request,
            "marketing.workflow_policy_saved",
            target=current,
            branch=branch,
            changes={"before": before, "after": dict(form.cleaned_data)},
        )
        return redirect("marketing:index")
    return render(
        request,
        "marketing/form.html",
        {"form": form, "title": f"Workflow settings for {branch}"},
        status=400 if form.is_bound else 200,
    )


@never_cache
@manager_or_owner_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
def consent(request, pk):
    customer = get_object_or_404(customers_owned_by(request.user), pk=pk)
    form = ConsentForm(request.POST if request.method == "POST" else None, allow_reinstate=is_owner(request.user))
    if request.method == "POST" and form.is_valid():
        try:
            services.set_consent(request, customer.pk, **form.cleaned_data)
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            return redirect("marketing:consent", pk=pk)
    decisions = Consent.objects.filter(customer=customer).select_related("recorded_by").order_by("-id")[:30]
    return render(
        request,
        "marketing/consent.html",
        {"customer": customer, "form": form, "decisions": decisions},
        status=400 if form.is_bound else 200,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def lead(request, pk):
    enquiries = leads_for(request.user).select_related("branch")
    if request.method == "POST":
        if not (is_owner(request.user) or is_manager(request.user)):
            raise PermissionDenied
        enquiries = enquiries.select_for_update(of=("self",))
    enquiry = get_object_or_404(enquiries, pk=pk)
    attribution = Attribution.objects.filter(lead=enquiry, branch=enquiry.branch).first()
    form = AttributionForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        workflows.capture_history(enquiry)
        if Attribution.objects.filter(lead=enquiry).exists():
            form.add_error(None, "This enquiry already has a recorded first touch.")
        else:
            services.record_attribution(enquiry, request=request, **form.cleaned_data)
            services.refresh_score(enquiry)
            return redirect("marketing:lead", pk=pk)
    score = LeadScore.objects.filter(lead=enquiry).first()
    breakdown = [
        (label, points, score.breakdown.get(key, 0) if score else 0)
        for key, (label, points) in services.SCORE_RULES.items()
    ]
    return render(
        request,
        "marketing/lead.html",
        {
            "lead": enquiry,
            "score": score,
            "form": form,
            "attribution": attribution,
            "rules": breakdown,
        },
        status=400 if form.is_bound else 200,
    )
