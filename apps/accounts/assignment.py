"""Shared branch + assignee form logic for records owned by a branch and a staff member.

Rules (see docs/architecture.md):
* Owners and managers choose the branch (within their visible branches) and the assignee
  (within ``assignable_staff``). The assignee must work in the chosen branch (owners excepted).
* Sales staff pick one of their own branches on create and are always the assignee;
  on edit they cannot change branch or assignee.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Q

from .permissions import assignable_staff, is_manager, is_owner, visible_branches


def can_reassign(user) -> bool:
    """Owners and managers choose branch and assignee; sales staff own what they create."""
    return is_owner(user) or is_manager(user)


class AssignmentFieldsMixin:
    """Mixin for ModelForms with ``branch`` and ``assigned_to`` fields. Call ``setup_assignment`` in __init__."""

    def setup_assignment(self, user, *, default_branch_id=None):
        self.user = user
        instance = self.instance
        editing = instance.pk is not None
        if editing and not can_reassign(user):
            del self.fields["branch"]
            del self.fields["assigned_to"]
            return

        branches = visible_branches(user).filter(Q(is_active=True) | Q(pk=instance.branch_id or 0))
        self.fields["branch"].queryset = branches
        if not editing:
            if default_branch_id and branches.filter(pk=default_branch_id).exists():
                self.fields["branch"].initial = default_branch_id
            elif len(branches) == 1:
                self.fields["branch"].initial = branches[0].pk

        if can_reassign(user):
            User = get_user_model()
            staff = assignable_staff(user).values("pk")
            current = instance.assigned_to_id or 0
            # Keep the current assignee selectable even if they were since deactivated.
            self.fields["assigned_to"].queryset = User.objects.filter(Q(pk__in=staff) | Q(pk=current)).order_by(
                "first_name", "username"
            )
            self.fields["assigned_to"].label_from_instance = lambda u: f"{u} ({u.get_role_display()})"
            self.fields["assigned_to"].label = "Assigned staff"
        else:
            del self.fields["assigned_to"]

    def validate_assignment(self, cleaned):
        branch = cleaned.get("branch")
        assignee = cleaned.get("assigned_to")
        if branch and assignee and not assignee.is_owner and not assignee.branches.filter(pk=branch.pk).exists():
            self.add_error("assigned_to", ValidationError(f"{assignee} does not work in {branch}."))
        if branch and "assigned_to" not in self.fields and not self.instance.pk:
            if not self.user.branches.filter(pk=branch.pk).exists():
                self.add_error("branch", "Choose one of your branches.")
        return cleaned

    def apply_owner_defaults(self, obj):
        """Sales staff always own records they create."""
        if not can_reassign(self.user):
            obj.assigned_to = self.user
        return obj
