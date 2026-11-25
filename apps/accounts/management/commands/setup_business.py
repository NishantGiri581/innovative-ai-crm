"""First-time setup: create the business record, a first branch and the first Owner.

Usage (interactive password prompt):
    python manage.py setup_business --business "My Showroom" --owner admin

Non-interactive (installer scripts): set CRM_OWNER_PASSWORD in the environment.
"""

import getpass
import os

from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.audit.services import record_event
from apps.organizations.models import Branch, Business


class Command(BaseCommand):
    help = "Create the business, its first branch and the first Owner account (first install only)."

    def add_arguments(self, parser):
        parser.add_argument("--business", required=True, help="Business name shown in the CRM.")
        parser.add_argument("--vertical", default="showroom", choices=Business.Vertical.values)
        parser.add_argument("--branch", default="Main Branch", help="Name of the first branch.")
        parser.add_argument("--branch-code", default="main")
        parser.add_argument("--owner", required=True, help="Owner username.")
        parser.add_argument("--first-name", default="Owner")

    def handle(self, *args, **opts):
        if User.objects.filter(role=User.Role.OWNER).exists():
            raise CommandError("An Owner already exists. Use the CRM to add staff, or reset_owner_password.")

        username = opts["owner"].strip().lower()
        password = os.environ.get("CRM_OWNER_PASSWORD")
        if not password:
            password = getpass.getpass("Owner password: ")
            if password != getpass.getpass("Confirm password: "):
                raise CommandError("Passwords do not match.")
        candidate = User(username=username, first_name=opts["first_name"])
        try:
            password_validation.validate_password(password, candidate)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc

        with transaction.atomic():
            business, _ = Business.objects.update_or_create(
                pk=Business.SINGLETON_ID, defaults={"name": opts["business"], "vertical": opts["vertical"]}
            )
            branch, _ = Branch.objects.get_or_create(
                code=opts["branch_code"].lower(), defaults={"business": business, "name": opts["branch"]}
            )
            owner = User(username=username, first_name=opts["first_name"], role=User.Role.OWNER)
            owner.set_password(password)
            owner.save()
            from apps.leads.services import enable_preset

            enable_preset(opts["vertical"], make_default=True)
            record_event(None, "setup.completed", target=business, actor=owner)

        self.stdout.write(self.style.SUCCESS(f"Business '{business}' ready. Owner '{username}' can now log in."))
