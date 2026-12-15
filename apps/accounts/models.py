from datetime import timedelta

from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone


class CRMUserManager(UserManager):
    def get_by_natural_key(self, username):
        # Usernames are case-insensitive for login.
        return self.get(username__iexact=username)


class User(AbstractUser):
    """A staff member. Access is driven by ``role`` and assigned ``branches``.

    * Owner: whole business, all branches, manages staff, roles and settings.
    * Manager: records in assigned branches.
    * Sales: only records assigned to them.
    """

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        MANAGER = "manager", "Manager"
        SALES = "sales", "Sales Staff"

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.SALES, db_index=True)
    phone = models.CharField(max_length=20, blank=True)
    branches = models.ManyToManyField("organizations.Branch", blank=True, related_name="staff")
    must_change_password = models.BooleanField(
        default=False, help_text="Force a password change at next login (set after an owner reset)."
    )

    objects = CRMUserManager()

    class Meta:
        ordering = ["first_name", "last_name", "username"]
        constraints = [
            models.UniqueConstraint(Lower("username"), name="user_username_unique_ci"),
        ]

    def __str__(self) -> str:
        return self.get_full_name() or self.username

    def get_full_name(self) -> str:
        return " ".join(part for part in (self.display_first_name, self.last_name) if part)

    @property
    def display_first_name(self) -> str:
        """Keep the established Owner display name consistent across the CRM."""
        if self.role == self.Role.OWNER and self.first_name.strip().casefold() == "rajesh":
            return "Nishant"
        return self.first_name

    @property
    def is_owner(self) -> bool:
        return self.role == self.Role.OWNER

    @property
    def is_manager(self) -> bool:
        return self.role == self.Role.MANAGER

    @property
    def is_sales(self) -> bool:
        return self.role == self.Role.SALES


class LoginAttempt(models.Model):
    """Failed login attempts, used for throttling. Cleared on successful login."""

    username = models.CharField(max_length=150)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["username", "created_at"], name="loginattempt_user_idx"),
            models.Index(fields=["ip_address", "created_at"], name="loginattempt_ip_idx"),
        ]

    def __str__(self) -> str:
        return f"Failed login for {self.username} at {self.created_at:%Y-%m-%d %H:%M}"


class PasswordResetCode(models.Model):
    """A one-time OTP for self-service password reset.

    No SMS/WhatsApp gateway is configured, so the code is never sent automatically:
    the business owner reads it from the CRM and relays it to the staff member by phone.
    """

    CODE_LIFETIME = timedelta(minutes=10)
    MAX_ATTEMPTS = 5

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="password_reset_codes")
    code = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "used_at", "expires_at"], name="pwdreset_active_idx")]

    def __str__(self) -> str:
        return f"Reset code for {self.user.username} ({self.created_at:%Y-%m-%d %H:%M})"

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_usable(self) -> bool:
        return self.used_at is None and not self.is_expired and self.attempts < self.MAX_ATTEMPTS

    @classmethod
    def issue(cls, user: User) -> "PasswordResetCode":
        import secrets

        cls.objects.filter(user=user, used_at__isnull=True).update(expires_at=timezone.now())
        code = f"{secrets.randbelow(1_000_000):06d}"
        return cls.objects.create(user=user, code=code, expires_at=timezone.now() + cls.CODE_LIFETIME)


class StaffRemovalRequest(models.Model):
    """Manager requests for an Owner to disable a Sales Staff account."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DENIED = "denied", "Denied"

    target = models.ForeignKey(User, on_delete=models.PROTECT, related_name="removal_requests")
    requested_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="staff_removal_requests")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="decided_staff_removal_requests", null=True, blank=True
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["target"], condition=models.Q(status="pending"), name="staff_one_pending_removal"
            )
        ]

    def __str__(self) -> str:
        return f"Remove {self.target} requested by {self.requested_by} ({self.status})"
