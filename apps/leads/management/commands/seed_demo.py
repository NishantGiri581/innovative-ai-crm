"""Load fictional demo data for a client demo or for exploring the CRM locally.

    python manage.py seed_demo            # first time (database must have no customers yet)
    python manage.py seed_demo --reset    # wipe the WHOLE database and seed again (demo databases only)

Safety:
* Runs only when DEBUG is on (local dev settings) or CRM_ALLOW_DEMO_SEED=true is set for a
  dedicated demo installation. Never set that flag on a customer's live server.
* Without --reset it refuses to run if any customer already exists, so real data is never mixed
  with demo data. --reset flushes every table and needs typing the business name to confirm
  (or --yes for scripted demo resets).
* All names and numbers are fictional. Demo staff passwords are random and written to the
  git-ignored file .demo-credentials (never printed).
"""

from __future__ import annotations

import datetime as dt
import os
import random
import secrets
import subprocess  # noqa: S404 - runs the Windows ACL command with a fixed executable and script
import tempfile
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import RequestFactory
from django.utils import timezone

from apps.accounts.models import User
from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.followups.services import record_contact, schedule_in_transaction
from apps.leads.models import Activity, Lead, Pipeline
from apps.leads.selectors import leads_for
from apps.leads.services import enable_preset, move_stage
from apps.organizations.models import Branch, Business
from apps.sales.selectors import deals_for
from apps.sales.services import close_lost, record_payment
from apps.travel import booking_services
from apps.travel.models import TravelEnquiry
from apps.travel.services import record_quote

DEMO_PHONE_PREFIX = "+91900000"

STAFF = [
    # username, first, last, role, branch codes
    ("demo.manager", "Priya", "Nair", "manager", ["main", "andheri"]),
    ("demo.amit", "Amit", "Kumar", "sales", ["main"]),
    ("demo.sneha", "Sneha", "Patil", "sales", ["andheri"]),
    ("demo.thane", "Kavita", "Rao", "manager", ["thane"]),
    ("demo.ravi", "Ravi", "Joshi", "sales", ["thane"]),
]

FIRST = [
    "Aarav",
    "Vivaan",
    "Aditya",
    "Ishaan",
    "Ananya",
    "Diya",
    "Kabir",
    "Meera",
    "Rohan",
    "Tanvi",
    "Arjun",
    "Neha",
    "Siddharth",
    "Pooja",
    "Karan",
    "Riya",
    "Varun",
    "Nisha",
    "Harsh",
    "Simran",
    "Manish",
    "Divya",
]
LAST = ["Shah", "Mehta", "Iyer", "Kulkarni", "Desai", "Gupta", "Reddy", "Menon", "Bose", "Chopra", "Pillai"]
CITIES = ["Mumbai", "Thane", "Navi Mumbai", "Pune", "Kalyan"]
TRIPS = [
    ("Manali", "Mumbai", 2, 6, Decimal("38000")),
    ("Kerala", "Mumbai", 4, 7, Decimal("72000")),
    ("Dubai", "Mumbai", 2, 5, Decimal("95000")),
    ("Kashmir", "Pune", 3, 6, Decimal("64000")),
    ("Andaman", "Mumbai", 2, 6, Decimal("88000")),
    ("Rajasthan", "Thane", 5, 5, Decimal("54000")),
    ("Singapore", "Mumbai", 3, 5, Decimal("120000")),
    ("Ooty", "Pune", 4, 4, Decimal("31000")),
]


def _restrict_credentials_file(path):
    if os.name != "nt":
        path.chmod(0o600)
        return

    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        subprocess.run(  # noqa: S603 - path passed as data, with no command interpolation
            [
                str(powershell),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                """
                $ErrorActionPreference = 'Stop'
                $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
                $acl = New-Object System.Security.AccessControl.FileSecurity
                $acl.SetAccessRuleProtection($true, $false)
                $rule = [System.Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow')
                $acl.AddAccessRule($rule)
                Set-Acl -LiteralPath $env:CRM_DEMO_PRIVATE_FILE -AclObject $acl
                """,
            ],
            env={**os.environ, "CRM_DEMO_PRIVATE_FILE": str(path)},
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError):
        raise CommandError("Could not restrict access to the demo credentials file.") from None


@contextmanager
def _private_credentials_file(path):
    # Set access permissions while the file is empty, then publish the completed file atomically.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".demo-credentials-")
    temporary = Path(name)
    try:
        os.close(fd)
        _restrict_credentials_file(temporary)
        yield temporary
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class Command(BaseCommand):
    help = "Load fictional demo data (customers, enquiries, follow-ups, sales, bookings, payments)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Flush the WHOLE database first (demo DB only).")
        parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation with --reset.")
        parser.add_argument("--seed", type=int, default=2026, help="Random seed for repeatable data.")
        parser.add_argument(
            "--i-know-this-is-real-data",
            action="store_true",
            dest="force_real",
            help="Allow --reset even though the database contains non-demo customers. Destroys them.",
        )

    # ------------------------------------------------------------------ helpers

    def _req(self, user):
        request = RequestFactory().post("/")
        request.user = user
        request.META["REMOTE_ADDR"] = "127.0.0.1"
        return request

    def _phone(self):
        # Fictional numbers in one block so they are easy to recognise as demo data.
        self._n += 1
        return f"{DEMO_PHONE_PREFIX}{self._n:04d}"

    def _write_credentials(self, rows, path, temporary):
        lines = ["Local demo logins (fictional staff; localhost/LAN demo only)", "URL: http://127.0.0.1:8000", ""]
        new_owner = any(username == "owner" for username, _, _ in rows)
        if path.exists() and not new_owner:  # keep the existing owner's login only if it was not recreated
            existing = path.read_text(encoding="utf-8")
            owner = [ln for ln in existing.splitlines() if ln.startswith(("Username: owner", "Password:"))][:2]
            if owner and owner[0].startswith("Username: owner"):
                lines += ["Owner", *owner, ""]
        for username, role, password in rows:
            lines += [f"{role}", f"Username: {username}", f"Password: {password}", ""]
        temporary.write_text("\n".join(lines), encoding="utf-8")

    # ------------------------------------------------------------------ main

    def handle(self, *args, **opts):
        allowed = settings.DEBUG or getattr(settings, "CRM_ALLOW_DEMO_SEED", False)
        if not allowed:
            raise CommandError("Demo seeding is disabled here. It runs only with DEBUG or CRM_ALLOW_DEMO_SEED=true.")
        if opts["reset"]:
            real = Customer.objects.exclude(phone__startswith=DEMO_PHONE_PREFIX).count()
            if real and not opts["force_real"]:
                raise CommandError(
                    f"Refusing to reset: {real} customer(s) are not demo data (phones outside {DEMO_PHONE_PREFIX}…). "
                    "This looks like a real database."
                )
            business = Business.current()
            if not opts["yes"]:
                name = business.name if business else "(no business)"
                answer = input(f"This deletes ALL data in this database. Type the business name '{name}' to continue: ")
                if answer.strip() != name:
                    raise CommandError("Cancelled.")
        elif Customer.objects.exists():
            raise CommandError(
                "This database already has customers. seed_demo only runs on an empty CRM "
                "(or use --reset on a dedicated demo database)."
            )

        random.seed(opts["seed"])
        self._n = 0
        self._creds = []
        path = Path(getattr(settings, "CRM_DEMO_CREDENTIALS_FILE", Path(settings.BASE_DIR) / ".demo-credentials"))
        with _private_credentials_file(path) as temporary:
            if opts["reset"]:
                call_command("flush", interactive=False, verbosity=0)
            with transaction.atomic():
                summary = self._seed()
                self._write_credentials(self._creds, path, temporary)
        self.stdout.write(self.style.SUCCESS("Demo data loaded: " + ", ".join(f"{v} {k}" for k, v in summary.items())))
        self.stdout.write("Demo logins were written to .demo-credentials (git-ignored).")

    def _seed(self):
        today = timezone.localdate()
        now = timezone.now()
        business = Business.current() or Business.objects.create(name="Demo Holidays")

        branches = {}
        for code, name in (("main", "Main Branch"), ("andheri", "Andheri"), ("thane", "Thane")):
            branches[code], _ = Branch.objects.get_or_create(code=code, defaults={"business": business, "name": name})

        owner = User.objects.filter(role=User.Role.OWNER).first()
        creds = []
        if owner is None:
            pw = secrets.token_urlsafe(10)
            owner = User.objects.create_user("owner", password=pw, first_name="Owner", role=User.Role.OWNER)
            creds.append(("owner", "Owner", pw))

        staff = {}
        for username, first, last, role, codes in STAFF:
            pw = secrets.token_urlsafe(10)
            user = User.objects.filter(username=username).first()
            if user is None:
                user = User.objects.create_user(username, password=pw, first_name=first, last_name=last, role=role)
            else:
                user.set_password(pw)
                user.save(update_fields=["password"])
            user.branches.set([branches[c] for c in codes])
            staff[username] = user
            creds.append((username, "Manager" if role == "manager" else "Sales Staff", pw))
        self._creds = creds

        travel = enable_preset("travel", make_default=True)
        sales_people = [staff["demo.amit"], staff["demo.sneha"], staff["demo.ravi"]]
        home = {
            staff["demo.amit"]: branches["main"],
            staff["demo.sneha"]: branches["andheri"],
            staff["demo.ravi"]: branches["thane"],
        }

        def customer(i):
            person = sales_people[i % len(sales_people)]
            return Customer.objects.create(
                name=f"{random.choice(FIRST)} {random.choice(LAST)}",
                phone=self._phone(),
                city=random.choice(CITIES),
                branch=home[person],
                assigned_to=person,
                created_by=person,
            )

        def lead(cust, pipeline, requirement, source, value=None, days_ago=0):
            created = now - dt.timedelta(days=days_ago, hours=random.randint(0, 8))
            stage = pipeline.stages.filter(kind="open").order_by("position").first()
            obj = Lead.objects.create(
                customer=cust,
                pipeline=pipeline,
                stage=stage,
                status="open",
                branch=cust.branch,
                assigned_to=cust.assigned_to,
                created_by=cust.assigned_to,
                source=source,
                requirement=requirement,
                expected_value=value,
                last_activity_at=created,
            )
            Lead.objects.filter(pk=obj.pk).update(created_at=created)
            obj.refresh_from_db()
            Activity.objects.create(
                lead=obj,
                kind=Activity.Kind.CREATED,
                actor=cust.assigned_to,
                body=requirement,
                data={"source": obj.get_source_display(), "stage": stage.name},
                created_at=created,
            )
            return obj

        def stage(obj, key):
            target = obj.pipeline.stages.get(key=key)
            move_stage(self._req(obj.assigned_to), leads_for(obj.assigned_to), obj.pk, target.pk)
            obj.refresh_from_db()

        def followup(obj, due, channel="call", purpose=""):
            with transaction.atomic():
                locked = Lead.objects.select_for_update().get(pk=obj.pk)
                schedule_in_transaction(
                    self._req(obj.assigned_to), locked, due_at=due, channel=channel, purpose=purpose
                )

        counts = {"customers": 0, "enquiries": 0, "sales": 0, "bookings": 0, "payments": 0}

        # ---------------- travel: 10 enquiries (quotes, follow-ups, bookings, payments, one cancellation)
        for i, (dest, origin, pax, nights, price) in enumerate(TRIPS + TRIPS[:2]):
            c = customer(i + 1)
            obj = lead(
                c,
                travel,
                f"{dest} package",
                random.choice(["phone", "whatsapp", "website", "walk_in"]),
                days_ago=random.randint(1, 15),
            )
            counts["customers"] += 1
            counts["enquiries"] += 1
            start = today + dt.timedelta(days=random.choice([3, 5, 12, 20, 35, 50]))
            TravelEnquiry.objects.create(
                lead=obj,
                destination=dest,
                departure_city=origin,
                travel_start=start,
                travel_end=start + dt.timedelta(days=nights),
                travellers=pax,
                budget=price + Decimal("5000"),
                package_requirements="3-star hotel, breakfast, airport transfers",
            )
            user = obj.assigned_to
            req, scoped = self._req(user), leads_for(user)
            if i == 0:  # new enquiry, follow-up overdue
                followup(obj, now - dt.timedelta(days=1), purpose="Ask preferred hotel category")
                # A completed call from earlier today (shows in "Done today").
                record_contact(
                    req,
                    scoped,
                    obj.pk,
                    channel="call",
                    outcome="interested",
                    notes="Will confirm hotel preference by tomorrow.",
                    next_due_at=now + dt.timedelta(days=2),
                )
                continue
            stage(obj, "requirements")
            if i == 1:  # requirements collected, follow-up today
                followup(
                    obj, timezone.localtime().replace(hour=16, minute=30), channel="whatsapp", purpose="Send options"
                )
                continue
            record_quote(req, scoped, obj.pk, amount=price, currency="INR", shared_on=today - dt.timedelta(days=1))
            if i in (2, 3, 8):  # quote awaiting response
                followup(obj, now + dt.timedelta(days=1), purpose="Check if quote is fine")
                continue
            if i == 9:
                close_lost(req, scoped, obj.pk, reason="postponed", notes="Trip moved to next year.")
                continue
            booking = booking_services.confirm_booking(
                req,
                scoped,
                obj.pk,
                amount=price,
                trip_start=start,
                trip_end=start + dt.timedelta(days=nights),
                travellers=pax,
                won_on=today - dt.timedelta(days=random.randint(0, 3)),
            )
            counts["sales"] += 1
            counts["bookings"] += 1
            advance = (price * Decimal("0.3")).quantize(Decimal("1"))
            record_payment(
                req,
                deals_for(user),
                booking.deal_id,
                amount=advance,
                received_on=today,
                method="upi",
                reference=f"UPI{random.randint(100000, 999999)}",
            )
            counts["payments"] += 1
            if i == 4:  # fully paid
                record_payment(
                    req,
                    deals_for(user),
                    booking.deal_id,
                    amount=price - advance,
                    received_on=today,
                    method="bank",
                    reference=f"NEFT{random.randint(1000, 9999)}",
                )
                counts["payments"] += 1
            if i == 7:  # cancelled booking keeps its payment history
                manager = staff["demo.thane"] if obj.branch.code == "thane" else staff["demo.manager"]
                booking_services.cancel_booking(
                    self._req(manager), leads_for(manager), obj.pk, reason="Customer had a medical emergency"
                )

        counts["follow-ups"] = FollowUp.objects.count()
        counts["pipelines"] = Pipeline.objects.count()
        return counts
