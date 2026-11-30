"""Razorpay payment links. No card, UPI or bank detail is ever handled or stored by this CRM —
Razorpay's own hosted page collects it; the CRM only creates the link and later verifies a signed
webhook telling it the link was paid.

Outbound: ``create_payment_link`` creates a link for a deal's pending balance and returns its id
(stored as the ``OutboundTask``'s ``provider_reference``) plus the payable URL (in ``result``) so
it can be sent to the customer (by WhatsApp/email, once those are queued separately).

Inbound: ``verify_webhook_signature`` checks ``X-Razorpay-Signature`` (HMAC-SHA256 of the raw body
with ``RAZORPAY_WEBHOOK_SECRET``) before anything in a webhook payload is trusted — this is the
"server-side verification of a captured provider payment" the booking ledger is updated from; nothing
here ever marks a booking paid from the client-side redirect alone.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import re
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from django.conf import settings

from ..adapters import NeedsAttention, NotConfigured
from ..models import OutboundTask

API_BASE = "https://api.razorpay.com/v1"
REQUEST_TIMEOUT = 15
MAX_AMOUNT_RUPEES = Decimal("9999999999.99")
METHOD_MAP = {"card": "card", "upi": "upi", "netbanking": "bank", "wallet": "other", "emi": "card"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def is_valid_payment_link_id(value: str) -> bool:
    return isinstance(value, str) and len(value) <= 120 and re.fullmatch(r"plink_[A-Za-z0-9_-]+", value) is not None


def is_valid_payment_url(value: str) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed_url = urlparse(value)
        port = parsed_url.port
    except ValueError:
        return False
    return (
        parsed_url.scheme == "https"
        and parsed_url.hostname == "rzp.io"
        and parsed_url.username is None
        and parsed_url.password is None
        and port is None
        and bool(parsed_url.path)
    )


def is_configured() -> bool:
    return bool(
        settings.RAZORPAY_ENABLED
        and settings.RAZORPAY_KEY_ID
        and settings.RAZORPAY_KEY_SECRET
        and settings.RAZORPAY_WEBHOOK_SECRET
    )


def _require_config():
    if not is_configured():
        raise NotConfigured(
            "Razorpay is disabled or not fully configured: set RAZORPAY_ENABLED=true and all "
            "RAZORPAY_* credentials in crm.env — see docs/installation.md."
        )


def _auth_header() -> str:
    token = base64.b64encode(f"{settings.RAZORPAY_KEY_ID}:{settings.RAZORPAY_KEY_SECRET}".encode()).decode()
    return f"Basic {token}"


def create_payment_link(task: OutboundTask) -> tuple[str, dict]:
    """``task.payload``: ``{"amount": "1234.00", "description": ..., "customer_name": ...,
    "customer_phone": ..., "reference_id": ...}``. Amount is rupees; Razorpay wants paise."""
    _require_config()
    payload = task.payload
    try:
        amount = Decimal(str(payload["amount"]))
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Razorpay payment link needs a valid positive amount in rupees.") from exc
    try:
        has_valid_precision = amount == amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        has_valid_precision = False
    if not amount.is_finite() or amount <= 0 or amount > MAX_AMOUNT_RUPEES or not has_valid_precision:
        raise ValueError("Razorpay payment link amount must be positive and have at most two decimal places.")
    amount_paise = int(amount * 100)
    body = {
        "amount": amount_paise,
        "currency": "INR",
        "description": payload.get("description", ""),
        "reference_id": payload.get("reference_id", ""),
        "customer": {"name": payload.get("customer_name", ""), "contact": payload.get("customer_phone", "")},
        "notify": {"sms": False, "email": False},  # the CRM sends it itself, through its own channels
    }
    request = urllib.request.Request(  # noqa: S310 - fixed https://api.razorpay.com host
        f"{API_BASE}/payment_links",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Authorization": _auth_header(), "Content-Type": "application/json"},
    )
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            try:
                result = json.loads(response.read())
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise NeedsAttention(
                    "Razorpay's response was invalid; check the provider dashboard before retrying."
                ) from exc
    except urllib.error.HTTPError as exc:
        raise NeedsAttention(
            "Razorpay did not confirm link creation; check the provider dashboard before retrying."
        ) from exc
    except urllib.error.URLError as exc:
        raise NeedsAttention(
            "Razorpay link creation may have reached the provider; check its dashboard before retrying."
        ) from exc
    except http.client.HTTPException as exc:
        raise NeedsAttention("Razorpay's response was incomplete; check its dashboard before retrying.") from exc
    except (TimeoutError, OSError) as exc:
        raise NeedsAttention(
            "Razorpay link creation may have reached the provider; check its dashboard before retrying."
        ) from exc
    if not isinstance(result, dict):
        raise NeedsAttention("Razorpay returned an unexpected response; check the provider dashboard.")
    link_id = result.get("id")
    short_url = result.get("short_url", "")
    if not is_valid_payment_link_id(link_id) or not isinstance(short_url, str):
        raise NeedsAttention("Razorpay returned an invalid payment link; check the provider dashboard.")
    try:
        returned_amount = Decimal(str(result["amount"]))
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise NeedsAttention("Razorpay returned an invalid payment amount; check the provider dashboard.") from exc
    if returned_amount != amount_paise or result.get("currency") != "INR":
        raise NeedsAttention("Razorpay returned payment details that differ from the request.")
    if not is_valid_payment_url(short_url):
        raise NeedsAttention("Razorpay returned an invalid payment link; check the provider dashboard.")
    return link_id, {"short_url": short_url}


def verify_webhook_signature(raw_body: bytes, signature_header: str | None) -> bool:
    if not signature_header or not is_configured():
        return False
    expected = hmac.new(settings.RAZORPAY_WEBHOOK_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def parse_webhook_event(payload: dict) -> dict | None:
    """Only ``payment_link.paid`` is acted on (a payment actually completing); other events
    (``payment_link.created`` echoes, failed attempts, ...) and malformed bodies are ignored.
    Returns ``None`` for anything this integration doesn't act on."""
    if not isinstance(payload, dict):
        return None
    event = payload.get("event")
    if event != "payment_link.paid":
        return None
    payload_data = payload.get("payload")
    if not isinstance(payload_data, dict):
        return None
    link_data = payload_data.get("payment_link")
    payment_data = payload_data.get("payment")
    if not isinstance(link_data, dict) or not isinstance(payment_data, dict):
        return None
    link_entity = link_data.get("entity")
    payment_entity = payment_data.get("entity")
    if not isinstance(link_entity, dict) or not isinstance(payment_entity, dict):
        return None
    if not link_entity or not payment_entity:
        return None
    payment_id = payment_entity.get("id")
    payment_link_id = link_entity.get("id")
    if (
        not isinstance(payment_id, str)
        or not payment_id
        or len(payment_id) > 50
        or not isinstance(payment_link_id, str)
        or not payment_link_id
        or len(payment_link_id) > 120
    ):
        return None
    try:
        amount_paise = Decimal(str(payment_entity["amount"]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        return None
    if (
        not amount_paise.is_finite()
        or amount_paise <= 0
        or amount_paise > MAX_AMOUNT_RUPEES * 100
        or amount_paise != amount_paise.to_integral_value()
    ):
        return None
    method = payment_entity.get("method", "")
    if not isinstance(method, str):
        return None
    amount = (amount_paise / 100).quantize(Decimal("0.01"))
    return {
        "event_id": f"payment_link.paid:{payment_id}",
        "payment_link_id": payment_link_id,
        "payment_id": payment_id,
        # A string, not a Decimal: this dict is stored as-is in InboundEvent.payload (a JSONField).
        "amount": str(amount),
        "currency": payment_entity.get("currency", ""),
        "link_currency": link_entity.get("currency", ""),
        "payment_status": payment_entity.get("status", ""),
        "link_status": link_entity.get("status", ""),
        "method": METHOD_MAP.get(method, "other"),
    }
