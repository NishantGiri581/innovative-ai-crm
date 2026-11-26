"""Time the main pages per role on the current database (phase 8 profiling; test/demo installs only).

    python manage.py perf_profile [--runs 7] [--owner load.owner --manager load.manager01 --sales load.sales001]

Renders each page in-process (Django test client, no network, no Gunicorn) as each role and prints the median
wall time, the number of SQL queries and the time spent in SQL. Use it on a database filled by
generate_load_data to find slow queries; use loadtests/ (k6) for concurrency and capacity.
"""

from __future__ import annotations

import statistics
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.models import User
from apps.leads.selectors import leads_for

PAGES = [
    ("Home dashboard", "dashboard", ""),
    ("Customers", "customers:list", ""),
    ("Customer search: name", "customers:list", "q=Sharma"),
    ("Customer search: phone digits", "customers:list", "q=00012345"),
    ("Enquiries (open)", "leads:list", ""),
    ("Enquiry search", "leads:list", "q=Goa"),
    ("Pipeline board", "leads:board", ""),
    ("Follow-ups due today", "followups:list", "tab=today"),
    ("Follow-ups overdue", "followups:list", "tab=overdue"),
    ("Business dashboard + travel views", "reports:dashboard", ""),
    ("Assistant: departures this week", "assistant:home", "q=departures"),
    ("Assistant: pending balances", "assistant:home", "q=balances"),
]


class Command(BaseCommand):
    help = "Time the main pages per role (test/demo installs only)."

    def add_arguments(self, parser):
        parser.add_argument("--runs", type=int, default=7)
        parser.add_argument("--owner", default="load.owner")
        parser.add_argument("--manager", default="load.manager01")
        parser.add_argument("--sales", default="load.sales001")

    def handle(self, *args, **opts):
        if not (settings.DEBUG or getattr(settings, "CRM_ALLOW_DEMO_SEED", False)):
            raise CommandError("perf_profile is disabled here (needs DEBUG or CRM_ALLOW_DEMO_SEED=true).")
        host = (settings.ALLOWED_HOSTS or ["localhost"])[0].lstrip(".").replace("*", "localhost")
        rows = []
        for role in ("owner", "manager", "sales"):
            user = User.objects.filter(username=opts[role]).first()
            if not user:
                raise CommandError(f"User {opts[role]!r} not found (run generate_load_data first).")
            client = Client(HTTP_HOST=host)
            client.force_login(user)
            pages = list(PAGES)
            lead = leads_for(user).filter(status="won").order_by("-id").first()
            if lead:
                pages.append(("Travel enquiry with booking", reverse("leads:detail", args=[lead.pk]), None))
                pages.append(("Customer profile", reverse("customers:detail", args=[lead.customer_id]), None))
            for label, name, query in pages:
                if name == "reports:dashboard" and role == "sales":
                    continue
                url = name if query is None else reverse(name) + (f"?{query}" if query else "")
                rows.append((role, label, *self._measure(client, url, opts["runs"])))
        self.stdout.write(f"{'Role':8} {'Page':38} {'median ms':>10} {'queries':>8} {'SQL ms':>8}")
        for role, label, ms, queries, sql_ms in rows:
            self.stdout.write(f"{role:8} {label:38} {ms:10.1f} {queries:8d} {sql_ms:8.1f}")

    def _measure(self, client, url, runs):
        client.get(url, secure=True)  # warm-up (template and plan caches); secure: prod redirects plain HTTP
        times, sql = [], []
        queries = 0
        for _ in range(runs):
            with CaptureQueriesContext(connection) as ctx:
                start = time.perf_counter()
                response = client.get(url, secure=True)
                times.append((time.perf_counter() - start) * 1000)
            if response.status_code != 200:
                raise CommandError(f"{url} returned {response.status_code}")
            queries = len(ctx.captured_queries)
            sql.append(sum(float(q["time"]) for q in ctx.captured_queries) * 1000)
        return statistics.median(times), queries, statistics.median(sql)
