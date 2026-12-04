from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.accounts.permissions import owner_required, visible_branches
from apps.audit.services import model_changes, record_event

from .forms import BranchForm, BusinessForm
from .models import Branch, Business

BUSINESS_FIELDS = ["name", "vertical", "phone", "address", "gst_mode", "gstin", "gst_rate", "gst_sac"]
BRANCH_FIELDS = ["name", "code", "phone", "address", "is_active"]


@owner_required
@require_http_methods(["GET", "POST"])
def business_settings(request):
    business = get_object_or_404(Business, pk=Business.SINGLETON_ID)
    before = {f: getattr(business, f) for f in BUSINESS_FIELDS}
    form = BusinessForm(request.POST or None, instance=business)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            form.save()
            changes = model_changes(before, business, BUSINESS_FIELDS)
            if changes:
                record_event(request, "business.updated", target=business, changes=changes)
        messages.success(request, "Business details saved.")
        return redirect("organizations:business")
    return render(request, "organizations/business_form.html", {"form": form})


def branch_list(request):
    # Owners see every branch; managers and sales staff see their own.
    branches = visible_branches(request.user).order_by("-is_active", "name")
    return render(request, "organizations/branch_list.html", {"branches": branches})


@owner_required
@require_http_methods(["GET", "POST"])
def branch_create(request):
    business = get_object_or_404(Business, pk=Business.SINGLETON_ID)
    form = BranchForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                branch = form.save(commit=False)
                branch.business = business
                branch.save()
                record_event(request, "branch.created", target=branch, branch=branch)
        except IntegrityError:
            form.add_error(None, "Another branch with this name or code was just created. Choose a different one.")
            return render(request, "organizations/branch_form.html", {"form": form, "is_new": True})
        messages.success(request, f"Branch “{branch.name}” created.")
        return redirect("organizations:branch_list")
    return render(request, "organizations/branch_form.html", {"form": form, "is_new": True})


@owner_required
@require_http_methods(["GET", "POST"])
def branch_update(request, pk):
    branch = get_object_or_404(Branch, pk=pk)
    before = {f: getattr(branch, f) for f in BRANCH_FIELDS}
    form = BranchForm(request.POST or None, instance=branch)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            form.save()
            changes = model_changes(before, branch, BRANCH_FIELDS)
            if changes:
                record_event(request, "branch.updated", target=branch, branch=branch, changes=changes)
        messages.success(request, f"Branch “{branch.name}” saved.")
        return redirect("organizations:branch_list")
    return render(request, "organizations/branch_form.html", {"form": form, "branch": branch, "is_new": False})
