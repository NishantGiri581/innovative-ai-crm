"""Facebook/Instagram Lead Ads (Meta Graph API — the ``leadgen`` webhook field).

Meta's webhook only tells us a lead *exists* (``leadgen_id`` + which form/page/ad it came from);
the actual answers the person typed have to be fetched separately with a Page access token. This
module does that fetch and maps Meta's free-form ``field_data`` onto the same shape
``apps.integrations.services.intake_website_enquiry`` already accepts, so a Lead Ads submission
gets exactly the same customer/lead creation, duplicate handling and audit trail as everything
else in ``apps.integrations``.

Only the common field names (``full_name``/``first_name``+``last_name``, ``email``,
``phone_number``) are recognized by name — a form's own custom questions (e.g. "preferred travel
month") are kept, concatenated into the enquiry's message/notes, since their field *names* are
whatever the business typed when building the form and can't be guessed in advance.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import urllib.error
import urllib.request

from django.conf import settings

from ..adapters import NotConfigured, RetryableInboundError

GRAPH_BASE = "https://graph.facebook.com"
REQUEST_TIMEOUT = 15
KNOWN_FIELDS = {
    "full_name": "name",
    "first_name": "first_name",
    "last_name": "last_name",
    "email": "email",
    "phone_number": "phone",
}
ATTRIBUTION_ANSWERS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "referral", "campaign_id"}


def _require_config():
    if not settings.META_PAGE_ACCESS_TOKEN:
        raise NotConfigured(
            "Facebook/Instagram Lead Ads is not configured: set META_PAGE_ACCESS_TOKEN "
            "(and META_APP_SECRET, META_VERIFY_TOKEN for the webhook) — see docs/installation.md."
        )


def _get(path: str) -> dict:
    url = f"{GRAPH_BASE}/{settings.META_API_VERSION}/{path}"
    request = urllib.request.Request(  # noqa: S310 - fixed HTTPS host and validated lead ID
        url, headers={"Authorization": f"Bearer {settings.META_PAGE_ACCESS_TOKEN}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310 - fixed https host
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 429 or exc.code >= 500:
            raise RetryableInboundError("Meta lead lookup is temporarily unavailable.") from None
        raise RuntimeError(f"Meta Graph API returned HTTP {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError):
        raise RetryableInboundError("Meta lead lookup is temporarily unavailable.") from None


def verify_signature(raw_body: bytes, signature_header: str | None) -> bool:
    """Same ``X-Hub-Signature-256`` scheme as the WhatsApp webhook, keyed on this app's own secret
    (``META_APP_SECRET`` — usually a different Meta App from WhatsApp Business)."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    if not settings.META_APP_SECRET:
        return False
    expected = hmac.new(settings.META_APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.removeprefix("sha256="))


def fetch_lead(leadgen_id: str) -> dict:
    """The raw Graph API response for one lead: ``field_data`` plus ``ad_id``/``form_id``/etc."""
    _require_config()
    if not valid_lead_id(leadgen_id):
        raise ValueError("Invalid Meta lead ID.")
    return _get(f"{leadgen_id}?fields=field_data,ad_id,form_id,campaign_id,created_time")


def valid_lead_id(leadgen_id):
    return isinstance(leadgen_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,160}", leadgen_id) is not None


def parse_lead_fields(raw: dict) -> dict:
    """Map Meta's ``field_data`` (a list of ``{name, values: [...]}``) onto
    ``WebsiteEnquiryForm.cleaned_data``'s shape. Unrecognized questions are folded into
    ``message`` so nothing the customer typed is silently dropped."""
    answers: dict[str, str] = {}
    extra: list[str] = []
    for item in raw.get("field_data", []):
        name = item.get("name", "")
        value = (item.get("values") or [""])[0]
        if not isinstance(name, str) or not isinstance(value, str):
            raise ValueError("Invalid Meta lead answer.")
        key = KNOWN_FIELDS.get(name) or (name if name in ATTRIBUTION_ANSWERS else None)
        if key:
            answers[key] = value
        elif value:
            extra.append(f"{name}: {value}")

    name = answers.get("name") or " ".join(filter(None, [answers.get("first_name"), answers.get("last_name")]))
    data = {
        "name": name or "Facebook/Instagram lead",
        "phone": answers.get("phone", ""),
        "email": answers.get("email", ""),
        "destination": "",
        "travel_start": None,
        "travel_end": None,
        "travellers": None,
        "budget": None,
        "message": "; ".join(extra),
    }
    return data | {key: answers[key] for key in ATTRIBUTION_ANSWERS if key in answers}


def parse_webhook_payload(payload: dict) -> list[dict]:
    """Flatten Meta's ``entry[].changes[]`` (``field: "leadgen"``) into one dict per lead."""
    events = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            if change.get("field") != "leadgen":
                continue
            value = change.get("value", {})
            leadgen_id = value.get("leadgen_id")
            if type(leadgen_id) is int:
                leadgen_id = str(leadgen_id)
            if not valid_lead_id(leadgen_id):
                raise ValueError("Invalid Meta lead ID.")
            events.append(
                {
                    "event_id": f"leadgen:{leadgen_id}",
                    "leadgen_id": leadgen_id,
                    "form_id": value.get("form_id"),
                    "page_id": value.get("page_id"),
                    "ad_id": value.get("ad_id"),
                }
            )
    return events
