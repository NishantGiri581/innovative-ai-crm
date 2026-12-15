import logging
import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from apps.audit.services import model_changes, record_event

from . import throttle
from .dashboard_metrics import dashboard_trends
from .forms import CRMAuthenticationForm, ForgotPasswordForm, ResetWithCodeForm, StaffCreateForm, StaffUpdateForm
from .models import PasswordResetCode, User
from .permissions import can_manage_staff, is_sales, owner_required, visible_branches, visible_staff

logger = logging.getLogger(__name__)

STAFF_FIELDS = ["first_name", "last_name", "phone", "email", "role", "is_active"]


class CRMLoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = CRMAuthenticationForm
    redirect_authenticated_user = True

    LOCKED_MESSAGE = (
        "Too many failed login attempts. Please wait 15 minutes, or ask the business owner to reset your password."
    )

    def post(self, request, *args, **kwargs):
        username = request.POST.get("username", "")
        ip = throttle.client_ip(request)
        self._attempt = throttle.begin_attempt(username, ip) if throttle.normalize_username(username) else None
        if throttle.is_locked(username, ip, pending=1 if self._attempt else 0):
            if self._attempt:
                self._attempt.delete()  # refused attempts do not extend the lock
            logger.warning("Login blocked by throttle")
            # Unbound form: credentials are not checked at all while locked.
            form = self.get_form_class()(request, initial={"username": username[:150]})
            context = self.get_context_data(form=form, locked_message=self.LOCKED_MESSAGE)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        throttle.register_success(form.cleaned_data["username"])
        response = super().form_valid(form)
        record_event(self.request, "auth.login", target=form.get_user())
        return response

    def form_invalid(self, form):
        # The row inserted by begin_attempt is the failure record.
        return super().form_invalid(form)


class CRMPasswordChangeView(auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("dashboard")

    def form_valid(self, form):
        with transaction.atomic():
            user = form.save()
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
            record_event(self.request, "auth.password_changed", target=user)
        update_session_auth_hash(self.request, user)
        messages.success(self.request, "Your password has been changed.")
        return redirect(self.get_success_url())


RESET_SESSION_KEY = "pwd_reset_user_id"


@require_http_methods(["GET", "POST"])
def forgot_password_request(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = ForgotPasswordForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        username = form.cleaned_data["username"]
        user = User.objects.filter(username__iexact=username, is_active=True).first()
        if user:
            PasswordResetCode.issue(user)
            request.session[RESET_SESSION_KEY] = user.pk
            return redirect("accounts:password_reset_verify")
        # Same response whether or not the username exists, so the form cannot be used to probe accounts.
        form.add_error(
            None,
            "If that username exists, an OTP has been generated. "
            f"Call the business owner ({settings.OWNER_SUPPORT_PHONE}) to get the code.",
        )
    return render(request, "accounts/forgot_password.html", {"form": form})


@require_http_methods(["GET", "POST"])
def forgot_password_verify(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    user_id = request.session.get(RESET_SESSION_KEY)
    user = User.objects.filter(pk=user_id, is_active=True).first() if user_id else None
    if not user:
        return redirect("accounts:password_reset_request")
    form = ResetWithCodeForm(request.POST or None, user=user)
    if request.method == "POST" and form.is_valid():
        reset_code = PasswordResetCode.objects.filter(user=user, used_at__isnull=True).order_by("-created_at").first()
        code_ok = reset_code and reset_code.is_usable and reset_code.code == form.cleaned_data["code"]
        if not code_ok:
            if reset_code and reset_code.is_usable:
                PasswordResetCode.objects.filter(pk=reset_code.pk).update(attempts=F("attempts") + 1)
            form.add_error("code", "That code is incorrect or has expired. Request a new one.")
        else:
            with transaction.atomic():
                user.set_password(form.cleaned_data["new_password1"])
                user.must_change_password = False
                user.save(update_fields=["password", "must_change_password"])
                reset_code.used_at = timezone.now()
                reset_code.save(update_fields=["used_at"])
                throttle.register_success(user.username)
                record_event(request, "auth.password_reset_self_service", target=user)
            del request.session[RESET_SESSION_KEY]
            messages.success(request, "Your password has been reset. Log in with your new password.")
            return redirect("accounts:login")
    return render(request, "accounts/forgot_password_verify.html", {"form": form, "member": user})


@owner_required
def pending_reset_codes(request):
    codes = (
        PasswordResetCode.objects.filter(used_at__isnull=True, expires_at__gte=timezone.now())
        .select_related("user")
        .order_by("-created_at")
    )
    return render(request, "accounts/pending_reset_codes.html", {"codes": codes})


@login_required
def dashboard(request):
    """Show scoped work queues and the current enquiry pipeline."""
    from apps.followups.selectors import bucket_counts, bucket_filter, followups_for
    from apps.leads.models import Lead
    from apps.leads.selectors import leads_for
    from apps.travel.models import FixedDeparture, ManualTravelService

    user = request.user
    branches = list(visible_branches(user).filter(is_active=True))
    branch_id = request.GET.get("branch", "")
    selected_branch = next((branch for branch in branches if str(branch.pk) == branch_id), None)
    scoped = followups_for(user)
    visible_leads = leads_for(user)
    if selected_branch:
        scoped = scoped.filter(branch=selected_branch)
        visible_leads = visible_leads.filter(branch=selected_branch)
    leads = visible_leads.filter(status=Lead.Status.OPEN)
    stages = list(
        leads.values("pipeline_id", "stage_id", "pipeline__name", "stage__name")
        .annotate(count=Count("pk"), value=Sum("expected_value"))
        .order_by("pipeline__name", "pipeline_id", "stage__position", "stage_id")
    )
    max_stage_count = max((stage["count"] for stage in stages), default=1)
    related = ("lead__customer", "lead__stage", "lead__travel", "lead__pipeline", "assigned_to")
    context = {
        "branches": branches,
        "selected_branch": selected_branch,
        "counts": bucket_counts(scoped),
        "trends": dashboard_trends(scoped, visible_leads),
        "open_leads": sum(stage["count"] for stage in stages),
        "pipeline_value": sum(stage["value"] or 0 for stage in stages),
        "pipeline_stages": stages,
        "max_stage_count": max_stage_count,
        "multiple_pipelines": len({stage["pipeline_id"] for stage in stages}) > 1,
        "overdue": scoped.filter(bucket_filter("overdue")).select_related(*related).order_by("due_at")[:8],
        "today": scoped.filter(bucket_filter("today")).select_related(*related).order_by("due_at")[:8],
        "transfers": ManualTravelService.objects.filter(
            lead__in=visible_leads,
            kind=ManualTravelService.Kind.TRANSPORT,
            status__in=(ManualTravelService.Status.REQUESTED, ManualTravelService.Status.CONFIRMED),
            starts_at__gte=timezone.now(),
        )[:4],
    }
    if not is_sales(user):
        context["departures"] = FixedDeparture.objects.filter(
            status=FixedDeparture.Status.OPEN, departure_date__gte=timezone.localdate()
        ).select_related("package__destination")[:3]
    return render(request, "dashboard.html", context)


@login_required
def workspace_search(request):
    from apps.customers.selectors import customers_for, search_customers
    from apps.leads.selectors import leads_for, search_leads
    from apps.travel.models import FixedDeparture

    query = request.GET.get("q", "").strip()[:100]
    context = {"query": query, "show_departures": not is_sales(request.user)}
    if query:
        user = request.user
        context["customers"] = search_customers(customers_for(user), query).order_by("name", "pk")[:8]
        scoped_leads = leads_for(user)
        matching_leads = search_leads(scoped_leads, query).values("pk")
        context["enquiries"] = (
            scoped_leads.filter(Q(pk__in=matching_leads) | Q(travel__destination__icontains=query))
            .select_related("customer", "stage", "travel")
            .order_by("-updated_at", "-pk")[:8]
        )
        if context["show_departures"]:
            context["departures"] = FixedDeparture.objects.filter(
                Q(code__icontains=query)
                | Q(package__name__icontains=query)
                | Q(package__destination__name__icontains=query)
            ).select_related("package")[:8]
    template = (
        "accounts/_workspace_results.html" if request.GET.get("fragment") == "1" else "accounts/workspace_search.html"
    )
    return render(request, template, context)


@login_required
def staff_list(request):
    if is_sales(request.user):
        return redirect("staff:detail", pk=request.user.pk)
    qs = visible_staff(request.user).prefetch_related("branches").order_by("-is_active", "first_name", "username")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(
            Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(phone__icontains=q)
        )
    role = request.GET.get("role", "")
    if role in User.Role.values:
        qs = qs.filter(role=role)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "accounts/staff_list.html",
        {"page": page, "q": q, "role": role, "roles": User.Role.choices, "can_manage": can_manage_staff(request.user)},
    )


@login_required
def staff_detail(request, pk):
    # 404 rather than 403 so users cannot probe which staff IDs exist.
    member = get_object_or_404(visible_staff(request.user).prefetch_related("branches"), pk=pk)
    return render(
        request, "accounts/staff_detail.html", {"member": member, "can_manage": can_manage_staff(request.user)}
    )


@owner_required
@require_http_methods(["GET", "POST"])
def staff_create(request):
    form = StaffCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                member = form.save()
                record_event(
                    request,
                    "staff.created",
                    target=member,
                    changes={
                        "role": [None, member.role],
                        "branches": [None, sorted(b.code for b in member.branches.all())],
                    },
                )
        except IntegrityError:
            form.add_error("username", "This username was just taken. Choose another.")
            return render(request, "accounts/staff_form.html", {"form": form, "is_new": True})
        messages.success(request, f"Account for {member} created. Share the temporary password in person.")
        return redirect("staff:detail", pk=member.pk)
    return render(request, "accounts/staff_form.html", {"form": form, "is_new": True})


@owner_required
@require_http_methods(["GET", "POST"])
def staff_update(request, pk):
    if request.method != "POST":
        member = get_object_or_404(User, pk=pk)
        form = StaffUpdateForm(instance=member, acting_user=request.user)
        return render(request, "accounts/staff_form.html", {"form": form, "member": member, "is_new": False})

    with transaction.atomic():
        # Lock owner rows and the target before validating, so two owners
        # cannot demote each other concurrently and leave zero owners.
        list(User.objects.select_for_update().filter(Q(role=User.Role.OWNER) | Q(pk=pk)).order_by("pk"))
        member = get_object_or_404(User, pk=pk)
        before = {f: getattr(member, f) for f in STAFF_FIELDS}
        before_branches = sorted(b.code for b in member.branches.all())
        form = StaffUpdateForm(request.POST, instance=member, acting_user=request.user)
        if form.is_valid():
            form.save()
            changes = model_changes(before, member, STAFF_FIELDS)
            after_branches = sorted(b.code for b in member.branches.all())
            if after_branches != before_branches:
                changes["branches"] = [before_branches, after_branches]
            if changes:
                action = "staff.role_changed" if "role" in changes else "staff.updated"
                record_event(request, action, target=member, changes=changes)
            messages.success(request, f"Account for {member} saved.")
            return redirect("staff:detail", pk=member.pk)
    return render(request, "accounts/staff_form.html", {"form": form, "member": member, "is_new": False})


def _temporary_password() -> str:
    # Avoids look-alike characters so it can be read out at a desk.
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))


@owner_required
@require_POST
def staff_reset_password(request, pk):
    member = get_object_or_404(User, pk=pk)
    if member.pk == request.user.pk:
        messages.error(request, "Use “Change password” to change your own password.")
        return redirect("staff:detail", pk=member.pk)
    temporary = _temporary_password()
    with transaction.atomic():
        member.set_password(temporary)
        member.must_change_password = True
        member.save(update_fields=["password", "must_change_password"])
        throttle.register_success(member.username)  # lift any login lockout
        record_event(request, "staff.password_reset", target=member)
    # Shown once on this response only; never stored in plain text or logged.
    response = render(request, "accounts/staff_password_reset_done.html", {"member": member, "temporary": temporary})
    response["Cache-Control"] = "no-store"
    return response


def permission_denied(request, exception=None):
    return render(request, "errors/403.html", status=403)


def page_not_found(request, exception=None):
    return render(request, "errors/404.html", status=404)
