"""Parse and validate an enquiry CSV. Pure functions over the user's scope — no writes here."""

from __future__ import annotations

import csv
import datetime as dt
import io
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.accounts.permissions import assignable_staff, visible_branches
from apps.customers.models import Customer
from apps.customers.phone import normalize_phone
from apps.customers.selectors import customers_owned_by
from apps.leads.models import Lead

MAX_BYTES = 1_000_000
MAX_ROWS = 2_000

COLUMNS = [
    "name",
    "phone",
    "alt_phone",
    "email",
    "city",
    "source",
    "looking_for",
    "branch",
    "assigned_to",
    "next_followup",
    "notes",
    "destination",
    "departure_city",
    "travel_start",
    "travel_end",
    "travellers",
    "budget",
]
REQUIRED = ["name", "phone"]
ALIASES = {
    "requirement": "looking_for",
    "mobile": "phone",
    "customer": "name",
    "staff": "assigned_to",
    "followup": "next_followup",
    "start_date": "travel_start",
    "end_date": "travel_end",
    "pax": "travellers",
}
SOURCES = {
    "walk-in": "walk_in",
    "walk in": "walk_in",
    "walkin": "walk_in",
    "walk_in": "walk_in",
    "phone": "phone",
    "call": "phone",
    "whatsapp": "whatsapp",
    "website": "website",
    "web": "website",
    "referral": "referral",
    "social": "social",
    "instagram": "social",
    "facebook": "social",
    "other": "other",
}
SAMPLE = [
    [
        "Rahul Verma",
        "98765 01234",
        "",
        "",
        "Mumbai",
        "WhatsApp",
        "Goa family package",
        "main",
        "",
        "",
        "Prefers beach resort",
        "Goa",
        "Mumbai",
        "",
        "",
        "4",
        "50000",
    ],
]


class FileError(Exception):
    pass


def read_csv(upload) -> tuple[list[str], list[dict]]:
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise FileError(f"The file is larger than {MAX_BYTES // 1000} KB. Split it into smaller files.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FileError("The file is not UTF-8. In Excel use “Save as → CSV UTF-8 (comma delimited)”.") from exc
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise FileError("The file is empty or has no header row.")
    header = [ALIASES.get(h.strip().lower(), h.strip().lower()) for h in reader.fieldnames]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise FileError(f"Missing required column(s): {', '.join(missing)}. Download the template for the format.")
    unknown = [h for h in header if h and h not in COLUMNS]
    rows = []
    for i, record in enumerate(reader, start=2):  # row 1 is the header
        if i - 1 > MAX_ROWS:
            raise FileError(f"More than {MAX_ROWS} rows. Split the file.")
        values = {header[j]: (v or "").strip() for j, v in enumerate(record.values()) if j < len(header)}
        if any(values.values()):
            rows.append({"line": i, **{c: values.get(c, "") for c in COLUMNS}})
    if not rows:
        raise FileError("The file has a header but no data rows.")
    return unknown, rows


def _date(value, field, errors):
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    errors.append(f"{field}: use YYYY-MM-DD or DD-MM-YYYY")
    return None


def _number(value, field, errors, *, integer=False, minimum=0, maximum=None):
    if not value:
        return None
    try:
        number = Decimal(value.replace(",", "").replace("₹", "").strip())
    except InvalidOperation:
        errors.append(f"{field}: not a number")
        return None
    if number < minimum or (maximum is not None and number > maximum):
        errors.append(f"{field}: must be between {minimum} and {maximum or 'any'}")
        return None
    if integer:
        if number != number.to_integral_value():
            errors.append(f"{field}: must be a whole number")
            return None
        return int(number)
    return str(number.quantize(Decimal("0.01")))


def validate(user, pipeline, rows: list[dict]) -> list[dict]:
    """Return rows with ``errors`` (row is skipped), ``flags`` (shown for review) and resolved ids."""
    today = timezone.localdate()
    branches = {b.code.lower(): b for b in visible_branches(user).filter(is_active=True)}
    default_branch = next(iter(branches.values())) if len(branches) == 1 else None
    staff = {u.username.lower(): u for u in assignable_staff(user)}
    owned = customers_owned_by(user)
    seen_phones: dict[str, int] = {}
    out = []
    for row in rows:
        errors, flags = [], []
        name = " ".join(row["name"].split())
        if not name:
            errors.append("name is required")
        phone = alt = ""
        try:
            phone = normalize_phone(row["phone"])
        except ValidationError as exc:
            errors.append(f"phone: {exc.messages[0]}")
        if row["alt_phone"]:
            try:
                alt = normalize_phone(row["alt_phone"])
            except ValidationError as exc:
                errors.append(f"alt_phone: {exc.messages[0]}")
        branch = branches.get(row["branch"].lower()) if row["branch"] else default_branch
        if branch is None:
            errors.append(
                "branch: enter one of your branch codes " + ", ".join(sorted(branches))
                if row["branch"]
                else "branch is required (you have more than one branch)"
            )
        assignee = None
        if row["assigned_to"]:
            assignee = staff.get(row["assigned_to"].lower())
            if assignee is None:
                errors.append("assigned_to: not a staff username you can assign")
            elif branch and not assignee.is_owner and not assignee.branches.filter(pk=branch.pk).exists():
                errors.append(f"assigned_to: {assignee.username} does not work in {branch.code}")
        source = SOURCES.get(row["source"].lower(), "csv_import") if row["source"] else "csv_import"
        if row["source"] and row["source"].lower() not in SOURCES:
            flags.append(f"source “{row['source']}” not recognised → CSV import")
        followup = _date(row["next_followup"], "next_followup", errors)
        if followup and followup < today:
            errors.append("next_followup: date is in the past")

        travel = None
        if pipeline.is_travel:
            from apps.travel.forms import TravelEnquiryForm

            form = TravelEnquiryForm(
                {
                    "destination": row["destination"],
                    "departure_city": row["departure_city"],
                    "travel_start": (_date(row["travel_start"], "travel_start", errors) or ""),
                    "travel_end": (_date(row["travel_end"], "travel_end", errors) or ""),
                    "travellers": row["travellers"] or "1",
                    "budget": (_number(row["budget"], "budget", errors) or ""),
                }
            )
            if form.is_valid():
                travel = {
                    k: (str(v) if v is not None else None)
                    for k, v in form.cleaned_data.items()
                    if k in ("destination", "departure_city", "travel_start", "travel_end", "travellers", "budget")
                }
            else:
                errors += [f"{f}: {m}" for f, ms in form.errors.items() for m in ms if f"{f}:" not in " ".join(errors)]

        existing_id = None
        if phone:
            match = (
                Customer.objects.active().filter(phone__in=[p for p in (phone, alt) if p]).first()
                or Customer.objects.active().filter(alt_phone=phone).first()
            )
            if match is not None:
                if owned.filter(pk=match.pk).exists():
                    existing_id = match.pk
                    flags.append(f"existing customer “{match.name}” — enquiry will be added to that record")
                    open_same = Lead.objects.filter(customer=match, pipeline=pipeline, status="open").exists()
                    if open_same:
                        flags.append("this customer already has an open enquiry in this pipeline")
                else:
                    errors.append("phone belongs to a customer outside your branches — ask the owner")
            if phone in seen_phones:
                flags.append(f"same phone as row {seen_phones[phone]} — both enquiries go to one customer")
            else:
                seen_phones[phone] = row["line"]

        out.append(
            {
                **row,
                "name": name,
                "phone_n": phone,
                "alt_n": alt,
                "source_n": source,
                "branch_id": branch.pk if branch else None,
                "branch_code": branch.code if branch else "",
                "assignee_id": assignee.pk if assignee else None,
                "followup": str(followup) if followup else None,
                "travel": travel,
                "existing_customer": existing_id,
                "errors": errors,
                "flags": flags,
            }
        )
    return out
