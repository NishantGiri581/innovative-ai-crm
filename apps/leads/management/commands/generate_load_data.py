"""Generate a large, representative, fictional dataset for performance and load testing (phase 8).

    CRM_LOAD_PASSWORD=... python manage.py generate_load_data --customers 50000 --branches 10 --sales 100

Unlike seed_demo (a small, hand-written story for demos) this bulk-inserts tens of thousands of rows spread
over --months of history with a realistic mix: older enquiries are mostly closed (won/lost), recent ones mostly
open; a pending follow-up on every open enquiry (a few days of overdue backlog); quotes, bookings and partial
payments leaving pending balances; trips in the past, this week and later. Every row satisfies the same
database constraints as data entered through the app.

Safety (same rules as seed_demo):
* Runs only with DEBUG or CRM_ALLOW_DEMO_SEED=true (a dedicated test/demo install), never on a live server.
* Refuses to run unless the database is completely empty (no business, branches, staff or customers): it is
  never applied to an install that is being set up for real use, even if the flag was left on.
* All names and numbers are fictional; phones are in the +91 7xxxxxxxxx block reserved for load data.
* Staff logins: load.owner, load.manager01.., load.sales001.. — all with the password from CRM_LOAD_PASSWORD
  or --password-stdin (never printed or stored), so a load-test tool can log in as any of them.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import getpass
import os
import random
import sys
import time
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.customers.models import Customer
from apps.followups.models import FollowUp
from apps.leads.models import Activity, Lead, Stage
from apps.leads.services import enable_preset
from apps.organizations.models import Branch, Business
from apps.sales.models import Deal, LostReason, Payment
from apps.travel.models import TravelBooking, TravelEnquiry

LOAD_PHONE_PREFIX = "+917"
BATCH = 2000

FIRST = "Aarav Vivaan Aditya Arjun Sai Reyansh Krishna Ishaan Ananya Diya Aadhya Saanvi Myra Kiara Riya Neha Pooja \
Rohit Karan Vikram Meera Kavya Tanvi Nikhil Sameer Farhan Zoya Imran Gurpreet Harpreet Simran Rahul".split()
LAST = "Sharma Verma Patil Joshi Nair Iyer Reddy Khan Shaikh Singh Gill Mehta Shah Desai Kulkarni Rao Das Bose \
Gupta Jain Kapoor Malhotra Pillai Menon Fernandes D'Souza".split()
CITIES = "Mumbai Pune Thane Navi-Mumbai Nashik Nagpur Ahmedabad Surat Bengaluru Hyderabad Chennai Delhi".split()
TRIPS = [  # destination, typical budget per person
    ("Goa", 12000),
    ("Manali", 15000),
    ("Kerala", 22000),
    ("Kashmir", 25000),
    ("Rajasthan", 18000),
    ("Andaman", 30000),
    ("Ooty", 10000),
    ("Dubai", 45000),
    ("Singapore", 55000),
    ("Thailand", 40000),
    ("Bali", 50000),
    ("Maldives", 85000),
    ("Europe", 180000),
    ("Sikkim", 20000),
    ("Ladakh", 28000),
]
SOURCES = [("walk_in", 25), ("phone", 25), ("whatsapp", 25), ("website", 10), ("referral", 10), ("social", 5)]
METHODS = ["upi", "upi", "upi", "bank", "cash", "card", "cheque"]
LOST_REASONS = ["price", "competitor", "not_interested", "no_response", "postponed", "other"]
OUTCOMES = ["connected", "interested", "callback", "no_answer", "busy", "message_sent"]

_TIMESTAMP_FIELDS = [
    (Customer, "created_at"),
    (Customer, "updated_at"),
    (Lead, "created_at"),
    (Lead, "updated_at"),
    (FollowUp, "created_at"),
    (Deal, "created_at"),
    (Payment, "created_at"),
    (TravelEnquiry, "updated_at"),
    (TravelBooking, "updated_at"),
]


@contextlib.contextmanager
def explicit_timestamps():
    """Let bulk_create keep the historical created_at/updated_at values we set (auto_now* would overwrite)."""
    saved = []
    for model, name in _TIMESTAMP_FIELDS:
        field = model._meta.get_field(name)
        saved.append((field, field.auto_now, field.auto_now_add))
        field.auto_now = field.auto_now_add = False
    try:
        yield
    finally:
        for field, auto_now, auto_now_add in saved:
            field.auto_now, field.auto_now_add = auto_now, auto_now_add


def weighted(rng, pairs):
    return rng.choices([p[0] for p in pairs], weights=[p[1] for p in pairs])[0]


class Command(BaseCommand):
    help = "Bulk-generate a large fictional dataset for performance/load tests (test or demo installs only)."

    def add_arguments(self, parser):
        parser.add_argument("--customers", type=int, default=50_000)
        parser.add_argument("--branches", type=int, default=10)
        parser.add_argument("--sales", type=int, default=100, help="Sales staff (managers: one per branch).")
        parser.add_argument("--months", type=int, default=24, help="Months of history.")
        parser.add_argument("--second-enquiry", type=float, default=0.15, help="Share of customers with 2 enquiries.")
        parser.add_argument("--seed", type=int, default=2026)
        parser.add_argument(
            "--password-stdin",
            action="store_true",
            help="Read the staff password from stdin (instead of CRM_LOAD_PASSWORD).",
        )

    def handle(self, *args, **opts):
        if not (settings.DEBUG or getattr(settings, "CRM_ALLOW_DEMO_SEED", False)):
            raise CommandError("Load data generation is disabled here (needs DEBUG or CRM_ALLOW_DEMO_SEED=true).")
        if Customer.objects.exists():
            raise CommandError("This database already has customers. Use an empty test database.")
        if Business.objects.exists() or Branch.objects.exists() or User.objects.exists():
            raise CommandError(
                "This database already has a business, branches or staff. generate_load_data only runs on a freshly "
                "migrated, empty test database (do not run setup_business first)."
            )
        password = self._read_password(opts)
        if len(password) < 10:
            raise CommandError("Set CRM_LOAD_PASSWORD (10+ characters) for the generated staff logins.")
        for key in ("customers", "branches", "sales", "months"):
            if opts[key] < 1:
                raise CommandError(f"--{key} must be at least 1.")
        if opts["sales"] < opts["branches"]:
            raise CommandError("--sales must be at least --branches (every branch needs sales staff).")

        self.rng = random.Random(opts["seed"])  # noqa: S311 - repeatable fictional test data, not security
        started = time.monotonic()
        with transaction.atomic(), explicit_timestamps():
            counts = self._generate(opts, make_password(password))
        with connection.cursor() as cur:
            cur.execute("ANALYZE")
        took = time.monotonic() - started
        self.stdout.write(
            self.style.SUCCESS(
                f"Load data generated in {took:.0f} s: " + ", ".join(f"{v:,} {k}" for k, v in counts.items())
            )
        )

    def _read_password(self, opts):
        if not opts["password_stdin"]:
            return os.environ.get("CRM_LOAD_PASSWORD", "")
        if sys.stdin.isatty():
            return getpass.getpass("Password for the generated load.* logins: ")
        return sys.stdin.readline().rstrip("\r\n")

    # ------------------------------------------------------------------ generation

    def _generate(self, opts, password_hash):
        rng = self.rng
        now = timezone.now()
        today = timezone.localdate()
        span_days = opts["months"] * 30

        business = Business.objects.create(name="Load Test Holidays", vertical="travel")
        pipeline = enable_preset("travel", make_default=True)
        stages = {s.key: s for s in Stage.objects.filter(pipeline=pipeline)}

        branches = Branch.objects.bulk_create(
            [
                Branch(business=business, name=f"Load Branch {i:02d}", code=f"load{i:02d}")
                for i in range(1, opts["branches"] + 1)
            ]
        )
        User.objects.create(
            username="load.owner", first_name="Load", last_name="Owner", role="owner", password=password_hash
        )
        managers = User.objects.bulk_create(
            [
                User(
                    username=f"load.manager{i:02d}",
                    first_name=rng.choice(FIRST),
                    last_name=rng.choice(LAST),
                    role="manager",
                    password=password_hash,
                )
                for i in range(1, len(branches) + 1)
            ]
        )
        sales = User.objects.bulk_create(
            [
                User(
                    username=f"load.sales{i:03d}",
                    first_name=rng.choice(FIRST),
                    last_name=rng.choice(LAST),
                    role="sales",
                    password=password_hash,
                )
                for i in range(1, opts["sales"] + 1)
            ]
        )
        through = User.branches.through
        links = [through(user_id=m.pk, branch_id=b.pk) for m, b in zip(managers, branches, strict=True)]
        sales_by_branch = {b.pk: [] for b in branches}
        for i, user in enumerate(sales):
            branch = branches[i % len(branches)]
            links.append(through(user_id=user.pk, branch_id=branch.pk))
            sales_by_branch[branch.pk].append(user)
        through.objects.bulk_create(links)

        # --- customers (created over the whole span, slightly more in recent months: a growing business)
        customers = []
        for i in range(opts["customers"]):
            age = span_days * (rng.random() ** 1.3)
            created = now - dt.timedelta(days=age, minutes=rng.randint(0, 600))
            branch = rng.choice(branches)
            owner_user = rng.choice(sales_by_branch[branch.pk])
            customers.append(
                Customer(
                    branch=branch,
                    assigned_to=owner_user,
                    created_by=owner_user,
                    name=f"{rng.choice(FIRST)} {rng.choice(LAST)}",
                    phone=f"{LOAD_PHONE_PREFIX}{i:09d}",
                    email=f"load{i}@example.invalid" if rng.random() < 0.3 else "",
                    city=rng.choice(CITIES),
                    created_at=created,
                    updated_at=created,
                )
            )
        Customer.objects.bulk_create(customers, batch_size=BATCH)

        # --- enquiries with travel details
        leads, travel, plan = [], [], []
        for cust in customers:
            n = 2 if rng.random() < opts["second_enquiry"] else 1
            for k in range(n):
                created = cust.created_at + dt.timedelta(days=k * rng.uniform(30, 200))
                if created > now:  # keep it between the customer's creation and now
                    created = cust.created_at + (now - cust.created_at) * rng.uniform(0.5, 0.95)
                age_days = (now - created).days
                if age_days > 45:
                    status = weighted(rng, [("won", 22), ("lost", 50), ("open", 28)])
                else:
                    status = weighted(rng, [("won", 8), ("lost", 12), ("open", 80)])
                dest, per_person = rng.choice(TRIPS)
                travellers = rng.choice([1, 2, 2, 2, 3, 4, 4, 5, 6, 8])
                budget = Decimal(per_person * travellers * rng.uniform(0.8, 1.3)).quantize(Decimal("1"))
                closed_at = None
                if status != "open":
                    closed_at = min(created + dt.timedelta(days=rng.uniform(2, 30)), now)
                # Trips start after the booking is confirmed (and after the enquiry for open/lost ones).
                start_from = timezone.localtime(closed_at).date() if closed_at else created.date()
                start = start_from + dt.timedelta(days=rng.randint(5, 110))
                end = start + dt.timedelta(days=rng.randint(2, 9))
                cancelled = status == "won" and rng.random() < 0.05
                if status == "open":
                    stage_key = weighted(
                        rng, [("new", 30), ("requirements", 25), ("quote_shared", 25), ("follow_up", 20)]
                    )
                elif status == "lost":
                    stage_key = "lost"
                else:
                    # A cancelled booking keeps its stage (as cancel_booking does).
                    stage_key = "trip_completed" if end < today and not cancelled else "booking_confirmed"
                quoted = (
                    status == "won"
                    or stage_key in ("quote_shared", "follow_up")
                    or (status == "lost" and rng.random() < 0.5)
                )
                last = closed_at or min(created + dt.timedelta(days=rng.uniform(0, 20)), now)
                quote_on = None
                if quoted:  # between the enquiry and its close (or last activity), never in the future
                    latest = timezone.localtime(last).date()
                    quote_on = min(created.date() + dt.timedelta(days=rng.randint(0, 6)), latest)
                branch = cust.branch
                assignee = cust.assigned_to if rng.random() < 0.85 else rng.choice(sales_by_branch[branch.pk])
                lead = Lead(
                    customer=cust,
                    pipeline=pipeline,
                    stage=stages[stage_key],
                    status=status,
                    branch=branch,
                    assigned_to=assignee,
                    created_by=assignee,
                    source=weighted(rng, SOURCES),
                    requirement=f"{dest} trip for {travellers}",
                    expected_value=budget,
                    created_at=created,
                    updated_at=last,
                    last_activity_at=last,
                    closed_at=closed_at,
                )
                leads.append(lead)
                quoted_amount = (budget * Decimal(rng.uniform(0.9, 1.15))).quantize(Decimal("1")) if quoted else None
                travel.append(
                    TravelEnquiry(
                        destination=dest,
                        departure_city=rng.choice(CITIES[:6]),
                        travel_start=start,
                        travel_end=end,
                        travellers=travellers,
                        budget=budget,
                        quoted_amount=quoted_amount,
                        quote_shared_on=quote_on,
                        updated_at=last,
                    )
                )
                plan.append((lead, status, quoted_amount, quote_on, start, end, travellers, dest, cancelled))
        Lead.objects.bulk_create(leads, batch_size=BATCH)
        for lead, te in zip(leads, travel, strict=True):
            te.lead_id = lead.pk
        TravelEnquiry.objects.bulk_create(travel, batch_size=BATCH)

        # --- deals, bookings, payments, follow-ups and timeline
        deals, bookings, deal_rows = [], [], []
        followups, activities = [], []
        for lead, status, quoted_amount, quote_on, start, end, travellers, dest, cancelled in plan:
            created = lead.created_at
            activities.append(Activity(lead=lead, kind="created", actor=lead.created_by, created_at=created))
            if quote_on:
                activities.append(
                    Activity(
                        lead=lead,
                        kind="quote",
                        actor=lead.assigned_to,
                        data={"amount": str(quoted_amount), "currency": "INR", "shared_on": str(quote_on)},
                        created_at=self._on_day(quote_on, created, lead.last_activity_at),
                    )
                )
            # Done follow-ups between creation and the last activity.
            for _ in range(rng.choice([0, 1, 1, 2, 3])):
                when = created + (lead.last_activity_at - created) * rng.random()
                followups.append(
                    FollowUp(
                        lead=lead,
                        branch_id=lead.branch_id,
                        assigned_to=lead.assigned_to,
                        due_at=when,
                        channel=rng.choice(["call", "call", "whatsapp", "visit"]),
                        status="done",
                        created_by=lead.assigned_to,
                        created_at=created,
                        completed_at=when,
                        completed_by=lead.assigned_to,
                        outcome=rng.choice(OUTCOMES),
                    )
                )
                activities.append(Activity(lead=lead, kind="contact", actor=lead.assigned_to, created_at=when))
            if status == "open":
                # One pending follow-up: mostly upcoming, a few days of overdue backlog.
                due = now + dt.timedelta(hours=rng.uniform(-24 * 7, 24 * 21))
                set_at = min(lead.last_activity_at, due - dt.timedelta(hours=1))
                followups.append(
                    FollowUp(
                        lead=lead,
                        branch_id=lead.branch_id,
                        assigned_to=lead.assigned_to,
                        due_at=due,
                        channel=rng.choice(["call", "whatsapp"]),
                        purpose="Follow up on trip plan",
                        status="pending",
                        created_by=lead.assigned_to,
                        created_at=max(set_at, created),
                    )
                )
            elif status == "lost":
                activities.append(
                    Activity(
                        lead=lead,
                        kind="lost",
                        actor=lead.assigned_to,
                        data=self._lost_data(rng.choice(LOST_REASONS)),
                        created_at=lead.closed_at,
                    )
                )
            else:
                won_on = timezone.localtime(lead.closed_at).date()
                deal = Deal(
                    lead=lead,
                    customer_id=lead.customer_id,
                    branch_id=lead.branch_id,
                    assigned_to=lead.assigned_to,
                    amount=quoted_amount,
                    won_on=won_on,
                    closed_by=lead.assigned_to,
                    created_at=lead.closed_at,
                    status="cancelled" if cancelled else "active",
                    cancelled_at=min(lead.closed_at + dt.timedelta(days=1), now) if cancelled else None,
                    cancelled_by=lead.assigned_to if cancelled else None,
                    cancel_reason="Customer cancelled the trip" if cancelled else "",
                )
                deals.append(deal)
                deal_rows.append((deal, start, end, travellers, dest, cancelled))
                activities.append(
                    Activity(
                        lead=lead,
                        kind="won",
                        actor=lead.assigned_to,
                        data={"amount": str(quoted_amount), "from": "Quote Shared", "to": lead.stage.name},
                        created_at=lead.closed_at,
                    )
                )
        Deal.objects.bulk_create(deals, batch_size=BATCH)

        payments = []
        for n, (deal, start, end, travellers, dest, cancelled) in enumerate(deal_rows, start=1):
            booking_status = "cancelled" if cancelled else ("completed" if end < today else "confirmed")
            bookings.append(
                TravelBooking(
                    deal=deal,
                    reference=f"LT{n:07d}",
                    destination=dest,
                    trip_start=start,
                    trip_end=end,
                    travellers=travellers,
                    status=booking_status,
                    updated_at=deal.created_at,
                )
            )
            advance = (deal.amount * Decimal(rng.uniform(0.2, 0.4))).quantize(Decimal("1"))
            payments.append(self._payment(deal, deal.won_on, advance))
            balance = deal.amount - advance
            settled = end < today and rng.random() < 0.9 or rng.random() < 0.3
            if settled and not cancelled and balance > 0:
                paid_on = min(max(deal.won_on, start - dt.timedelta(days=rng.randint(3, 15))), today)
                payments.append(self._payment(deal, paid_on, balance))
        TravelBooking.objects.bulk_create(bookings, batch_size=BATCH)
        Payment.objects.bulk_create(payments, batch_size=BATCH)
        FollowUp.objects.bulk_create(followups, batch_size=BATCH)
        Activity.objects.bulk_create(activities, batch_size=BATCH)

        return {
            "branches": len(branches),
            "staff": 1 + len(managers) + len(sales),
            "customers": len(customers),
            "enquiries": len(leads),
            "follow-ups": len(followups),
            "deals": len(deals),
            "payments": len(payments),
            "timeline entries": len(activities),
        }

    @staticmethod
    def _on_day(day, earliest, latest):
        """Midday on `day`, kept between `earliest` and `latest` (and never in the future)."""
        when = timezone.make_aware(dt.datetime.combine(day, dt.time(12)))
        return min(max(when, earliest), latest, timezone.now())

    @staticmethod
    def _lost_data(reason):
        return {"reason": reason, "reason_label": LostReason(reason).label, "from": "Follow-up"}

    def _payment(self, deal, on, amount):
        return Payment(
            deal=deal,
            received_on=on,
            amount=amount,
            method=self.rng.choice(METHODS),
            recorded_by=deal.assigned_to,
            created_at=self._on_day(on, deal.created_at, timezone.now()),
        )
