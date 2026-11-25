"""Phone number normalization.

Stored format is E.164-like: ``+`` followed by country code and number, digits only,
e.g. ``+919876543210``. Numbers typed without ``+`` are national numbers of
``CRM_DEFAULT_COUNTRY_CODE`` (India in v1). Accepted Indian inputs include:

    98765 43210 · 098765-43210 · 919876543210 · +91 98765 43210 · 0091 9876543210
    022-23456789 (landline with STD code)
"""

from __future__ import annotations

import re

from django.conf import settings
from django.core.exceptions import ValidationError

_NON_DIGITS = re.compile(r"\D+")
NATIONAL_LENGTH = 10  # India


def normalize_phone(raw: str | None) -> str:
    text = (raw or "").strip()
    if not text:
        raise ValidationError("Enter a phone number.", code="required")
    if re.search(r"[A-Za-z]", text):
        raise ValidationError("Phone numbers can only contain digits, spaces, +, - and brackets.", code="invalid")

    international = text.startswith("+")
    digits = _NON_DIGITS.sub("", text)
    if digits.startswith("00"):
        international = True
        digits = digits[2:]

    cc = settings.CRM_DEFAULT_COUNTRY_CODE
    if not international:
        if len(digits) == NATIONAL_LENGTH + 1 and digits.startswith("0"):
            digits = digits[1:]
        elif len(digits) == NATIONAL_LENGTH + len(cc) and digits.startswith(cc):
            digits = digits[len(cc) :]
        if len(digits) != NATIONAL_LENGTH or digits.startswith("0"):
            raise ValidationError(
                f"Enter a {NATIONAL_LENGTH}-digit number, or start with + and the country code.", code="invalid"
            )
        digits = cc + digits

    if digits.startswith(cc) and len(digits) != len(cc) + NATIONAL_LENGTH:
        raise ValidationError(f"Indian numbers have {NATIONAL_LENGTH} digits after +{cc}.", code="invalid")
    if not 8 <= len(digits) <= 15 or digits.startswith("0"):
        raise ValidationError("This does not look like a valid phone number.", code="invalid")
    return "+" + digits


def search_digits(query: str) -> str | None:
    """Digits to use for a partial phone search, or None if the query is not phone-like."""
    stripped = query.strip()
    if not stripped or re.search(r"[A-Za-z@]", stripped):
        return None
    digits = _NON_DIGITS.sub("", stripped)
    if len(digits) < 4:
        return None
    try:
        return normalize_phone(stripped)[1:]  # full number: match exactly on all its digits
    except ValidationError:
        return digits.lstrip("0") or None


def format_phone(value: str | None) -> str:
    """Human display: +91 98765 43210."""
    if not value:
        return ""
    cc = settings.CRM_DEFAULT_COUNTRY_CODE
    if value.startswith("+" + cc) and len(value) == 1 + len(cc) + NATIONAL_LENGTH:
        national = value[1 + len(cc) :]
        return f"+{cc} {national[:5]} {national[5:]}"
    return value
