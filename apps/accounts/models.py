from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models.functions import Lower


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
