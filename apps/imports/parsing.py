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
    """Read the CSV by position (``csv.reader``), so blank or repeated header cells can never
    shift values into the wrong field. Extra cells beyond the header are ignored."""
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise FileError(f"The file is larger than {MAX_BYTES // 1000} KB. Split it into smaller files.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FileError("The file is not UTF-8. In Excel use “Save as → CSV UTF-8 (comma delimited)”.") from exc
    reader = csv.reader(io.StringIO(text))
    try:
        raw_header = next(reader)
    except StopIteration as exc:
        raise FileError("The file is empty or has no header row.") from exc
    except csv.Error as exc:
        raise FileError(f"The file is not a valid CSV ({exc}).") from exc
    header = [ALIASES.get(h.strip().lower(), h.strip().lower()) for h in raw_header]
    if not any(header):
        raise FileError("The file is empty or has no header row.")
    named = [h for h in header if h]
    dupes = sorted({h for h in named if named.count(h) > 1})
    if dupes:
        raise FileError(f"Column(s) appear more than once: {', '.join(dupes)}. Keep one of each.")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise FileError(f"Missing required column(s): {', '.join(missing)}. Download the template for the format.")
    unknown = [h for h in named if h not in COLUMNS]
    rows = []
    try:
        for i, cells in enumerate(reader, start=2):  # row 1 is the header
            if i - 1 > MAX_ROWS:
                raise FileError(f"More than {MAX_ROWS} rows. Split the file.")
            values = {h: (cells[j] if j < len(cells) else "").strip() for j, h in enumerate(header) if h in COLUMNS}
            if any(values.values()):
                rows.append({"line": i, **{c: values.get(c, "") for c in COLUMNS}})
    except csv.Error as exc:
        raise FileError(f"The file is not a valid CSV ({exc}).") from exc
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


LIMITS = {"name": 150, "city": 80, "email": 254, "notes": 2000}


def _travel_row_form_class():
    from apps.travel.forms import TravelEnquiryForm

    class TravelRowForm(TravelEnquiryForm):
        """Field and date rules of the travel form, without per-row model validation.

        ModelForm validation evaluates each DB check constraint with its own query (≈4 per row);
        the same constraints are enforced by PostgreSQL when the rows are inserted.
        """

        def _post_clean(self):
            pass

    return TravelRowForm


class _LazyForm:
    def __call__(self, *args, **kwargs):
        return _travel_row_form_class()(*args, **kwargs)


_TravelRowForm = _LazyForm()


def validate(user, pipeline, rows: list[dict]) -> list[dict]:
    """Return rows with ``errors`` (row is skipped), ``flags`` (shown for review) and resolved ids.

    Database lookups are batched (a fixed number of queries for any file size), so a 2,000-row
    file is validated quickly — this also runs again inside the confirm transaction.
    """
    from django.core.validators import validate_email
    from django.db.models import Q

    today = timezone.localdate()
    branches = {b.code.lower(): b for b in visible_branches(user).filter(is_active=True)}
    default_branch = next(iter(branches.values())) if len(branches) == 1 else None
    staff_users = list(assignable_staff(user).prefetch_related("branches"))
    staff = {u.username.lower(): u for u in staff_users}
    staff_branches = {u.pk: {b.pk for b in u.branches.all()} for u in staff_users}

    # Normalise every phone first, then resolve all matches with one query each.
    for row in rows:
        row["_phone"] = row["_alt"] = ""
        row["_phone_err"] = row["_alt_err"] = None
        try:
            row["_phone"] = normalize_phone(row["phone"])
        except ValidationError as exc:
            row["_phone_err"] = exc.messages[0]
        if row["alt_phone"]:
            try:
                row["_alt"] = normalize_phone(row["alt_phone"])
            except ValidationError as exc:
                row["_alt_err"] = exc.messages[0]
    all_phones = {p for r in rows for p in (r["_phone"], r["_alt"]) if p}
    matches = list(
        Customer.objects.active().filter(Q(phone__in=all_phones) | Q(alt_phone__in=all_phones)).order_by("pk")
    )
    by_phone: dict[str, Customer] = {}
    for c in matches:
        for p in (c.phone, c.alt_phone):
            if p and p not in by_phone:
                by_phone[p] = c
    owned_ids = set(customers_owned_by(user).filter(pk__in=[c.pk for c in matches]).values_list("pk", flat=True))
    open_pairs = set(
        Lead.objects.filter(customer__in=[c.pk for c in matches], pipeline=pipeline, status="open").values_list(
            "customer_id", flat=True
        )
    )

    seen_phones: dict[str, int] = {}
    out = []
    for row in rows:
        errors, flags = [], []
        name = " ".join(row["name"].split())
        if not name:
            errors.append("name is required")
        for field_name, limit in LIMITS.items():
            value = name if field_name == "name" else row[field_name]
            if len(value) > limit:
                errors.append(f"{field_name}: at most {limit} characters")
        email = row["email"].strip().lower()
        if email:
            try:
                validate_email(email)
            except ValidationError:
                errors.append("email: not a valid email address")
        if len(row["looking_for"]) > 200:
            flags.append("looking_for longer than 200 characters — it will be shortened")
        phone, alt = row.pop("_phone"), row.pop("_alt")
        phone_err, alt_err = row.pop("_phone_err"), row.pop("_alt_err")
        if phone_err:
            errors.append(f"phone: {phone_err}")
        if alt_err:
            errors.append(f"alt_phone: {alt_err}")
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
            elif branch and not assignee.is_owner and branch.pk not in staff_branches[assignee.pk]:
                errors.append(f"assigned_to: {assignee.username} does not work in {branch.code}")
        source = SOURCES.get(row["source"].lower(), "csv_import") if row["source"] else "csv_import"
        if row["source"] and row["source"].lower() not in SOURCES:
            flags.append(f"source “{row['source']}” not recognised → CSV import")
        followup = _date(row["next_followup"], "next_followup", errors)
        if followup and followup < today:
            errors.append("next_followup: date is in the past")

        travel = None
        if pipeline.is_travel:
            form = _TravelRowForm(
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
            match = by_phone.get(phone) or (by_phone.get(alt) if alt else None)
            if match is not None:
                if match.pk in owned_ids:
                    existing_id = match.pk
                    flags.append(f"existing customer “{match.name}” — enquiry will be added to that record")
                    if match.pk in open_pairs:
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
                "email": email,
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
