"""Console recovery for an Owner who has lost their password.

Requires shell access to the CRM server, which is the trust boundary for
owner recovery. Staff passwords are reset by an Owner inside the CRM.
"""

import getpass

from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts import throttle
from apps.accounts.models import User
from apps.audit.services import record_event


class Command(BaseCommand):
    help = "Set a new password for an Owner account (server console only)."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **opts):
        try:
            owner = User.objects.get(username__iexact=opts["username"], role=User.Role.OWNER)
        except User.DoesNotExist as exc:
            raise CommandError("No Owner account with that username.") from exc

        password = getpass.getpass("New password: ")
        if password != getpass.getpass("Confirm password: "):
            raise CommandError("Passwords do not match.")
        try:
            password_validation.validate_password(password, owner)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc

        with transaction.atomic():
            owner.set_password(password)
            owner.is_active = True
            owner.must_change_password = False
            owner.save(update_fields=["password", "is_active", "must_change_password"])
            throttle.register_success(owner.username)
            record_event(None, "auth.owner_password_reset_console", target=owner, actor=owner)
        self.stdout.write(self.style.SUCCESS("Owner password updated. Existing sessions are signed out."))
