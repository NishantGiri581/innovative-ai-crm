"""Server-side permission rules. The single source of truth for data scoping.

Every view, search, filter, report, export and assistant answer must build its
queryset through these helpers instead of filtering by hand.

Permission matrix (see docs/architecture.md for the full table):

=====================  ==========  ===================  =====================
Capability             Owner       Manager              Sales Staff
=====================  ==========  ===================  =====================
Business settings      edit        -                    -
Branches               manage all  view assigned        view assigned
Staff & roles          manage all  view in own branches view self only
CRM records            all         assigned branches    assigned to them in assigned branches
Audit history          all         -                    -
=====================  ==========  ===================  =====================
"""

from __future__ import annotations

from functools import wraps

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet

from apps.organizations.models import Branch


def _role(user) -> str | None:
    if not user or not user.is_authenticated or not user.is_active:
        return None
    return user.role


def is_owner(user) -> bool:
    return _role(user) == "owner"


def is_manager(user) -> bool:
    return _role(user) == "manager"


def is_sales(user) -> bool:
    return _role(user) == "sales"


def role_required(*roles):
    """Allow only authenticated, active users whose role is in ``roles``."""

    def decorator(view):
        @login_required
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if _role(request.user) not in roles:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


owner_required = role_required("owner")
manager_or_owner_required = role_required("owner", "manager")


def visible_branches(user) -> QuerySet[Branch]:
    role = _role(user)
    if role == "owner":
        return Branch.objects.all()
    if role in ("manager", "sales"):
        return Branch.objects.filter(staff=user)
    return Branch.objects.none()


def scope_records(user, qs: QuerySet, *, branch_field: str = "branch", assignee_field: str = "assigned_to") -> QuerySet:
    """Restrict a queryset of branch-owned, staff-assigned CRM records.

    Owner: everything. Manager: records in assigned branches.
    Sales: records assigned to them and in one of their assigned branches. Anyone else: nothing.
    """
    role = _role(user)
    if role == "owner":
        return qs
    if role == "manager":
        return qs.filter(**{f"{branch_field}__in": Branch.objects.filter(staff=user).values("pk")})
    if role == "sales":
        return qs.filter(
            **{
                assignee_field: user,
                f"{branch_field}__in": Branch.objects.filter(staff=user).values("pk"),
            }
        )
    return qs.none()


def visible_staff(user) -> QuerySet:
    User = get_user_model()
    role = _role(user)
    if role == "owner":
        return User.objects.all()
    if role == "manager":
        branch_ids = Branch.objects.filter(staff=user).values("pk")
        in_branches = User.objects.filter(branches__in=branch_ids, role="sales").values("pk")
        return User.objects.filter(Q(pk__in=in_branches) | Q(pk=user.pk))
    if role == "sales":
        return User.objects.filter(pk=user.pk)
    return User.objects.none()


def can_manage_staff(user) -> bool:
    return is_owner(user)


def can_create_staff(user) -> bool:
    return is_owner(user) or is_manager(user)


def assignable_staff(user, branch: Branch | None = None) -> QuerySet:
    """Active staff that ``user`` may assign records to, optionally within a branch.

    Owners work across all branches, so an Owner may also assign records to an Owner
    (e.g. a small travel agency where the owner serves customers directly). Managers and sales
    staff cannot assign to owners.
    """
    qs = visible_staff(user).filter(is_active=True)
    if not is_owner(user):
        qs = qs.exclude(role="owner")
    if branch is not None:
        qs = qs.filter(Q(branches=branch) | Q(role="owner"))
    if is_sales(user):
        qs = qs.filter(pk=user.pk)
    return qs.distinct()


def record_scope_q(user, prefix: str = "", *, branch_field: str = "branch", assignee_field: str = "assigned_to") -> Q:
    """The same rule as ``scope_records`` expressed as a ``Q`` on a related path (e.g.
    ``prefix="deal__lead__"``), so a query is scoped by joins instead of ``pk IN (scoped leads)``.
    (The manager rule still uses a small ``branch IN (my branches)`` subquery.)
    Owner: no restriction. Manager: assigned branches. Sales: assigned to them in their assigned branches.
    Others: nothing.
    """
    role = _role(user)
    if role == "owner":
        return Q()
    if role == "manager":
        return Q(**{f"{prefix}{branch_field}__in": Branch.objects.filter(staff=user).values("pk")})
    if role == "sales":
        branches = Branch.objects.filter(staff=user).values("pk")
        return Q(**{f"{prefix}{assignee_field}": user, f"{prefix}{branch_field}__in": branches})
    return Q(pk__in=[])
