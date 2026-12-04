"""WhatsApp Business (Meta Cloud API) — the one integration provider wired in so far.

Outbound: ``send`` posts an ``OutboundTask`` to the Cloud API's ``/messages`` endpoint and returns
the provider's message id (``task.mark_sent`` stores it). Needs
``WHATSAPP_ACCESS_TOKEN``/``WHATSAPP_PHONE_NUMBER_ID`` (see docs/installation.md); without them it
raises ``NotConfigured`` so the task lands as "needs attention" instead of retrying forever.

Inbound: Meta calls back a webhook (``apps.integrations.views.whatsapp_webhook``) for both
delivery-status updates and messages a customer sends. ``verify_signature`` checks
``X-Hub-Signature-256`` against ``WHATSAPP_APP_SECRET`` before anything in the payload is trusted;
``parse_webhook_payload`` turns Meta's nested JSON into a flat list of normalized events.

A template name/components for sending a *first* message outside the 24-hour customer-service
window (e.g. a quotation) must already be an **approved** WhatsApp template in Meta Business
Manager — this module cannot invent one; see docs/release.md.

No real send or webhook registration happens until WHATSAPP_* is actually configured — this file
makes no network call at import time, and every call site is reached only through
``process_outbox`` (outbound) or an inbound POST Meta itself makes (never from inside the CRM).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.error
import urllib.request

from django.conf import settings

from ..adapters import NotConfigured
from ..models import OutboundTask

GRAPH_BASE = "https://graph.facebook.com"
REQUEST_TIMEOUT = 15


def _require_config():
    if not (settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID):
        raise NotConfigured(
            "WhatsApp is not configured: set WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID (docs/installation.md)."
        )


def _post(path: str, body: dict) -> dict:
    url = f"{GRAPH_BASE}/{settings.WHATSAPP_API_VERSION}/{path}"
    request = urllib.request.Request(  # noqa: S310 - fixed https://graph.facebook.com host, never user input
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310 - fixed https host
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"WhatsApp API {exc.code}: {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"WhatsApp API unreachable: {exc.reason}") from exc


def send(task: OutboundTask) -> str:
    """``task.payload`` is ``{"to": "<E.164 digits, no +>", ...}`` plus either ``{"text": "..."}``
    for a free-form message (only valid inside Meta's 24h customer-service window) or
    ``{"template": {"name": ..., "language": "en", "components": [...]}}`` for a template send."""
    _require_config()
    to = task.payload.get("to")
    if not to:
        raise ValueError("WhatsApp task payload is missing 'to'.")

    if "template" in task.payload:
        tpl = task.payload["template"]
        message = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "template",
            "template": {
                "name": tpl["name"],
                "language": {"code": tpl.get("language", "en")},
                **({"components": tpl["components"]} if tpl.get("components") else {}),
            },
        }
    else:
        message = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": task.payload.get("text", "")},
        }

    result = _post(f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages", message)
    messages = result.get("messages") or []
    if not messages:
        raise RuntimeError(f"WhatsApp API returned no message id: {result}")
    return messages[0]["id"]


def verify_signature(raw_body: bytes, signature_header: str | None) -> bool:
    """``X-Hub-Signature-256`` is ``sha256=<hex hmac of the raw request body>`` keyed on the Meta
    app secret. Reject anything that doesn't match rather than trust an unsigned/forged payload."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    if not settings.WHATSAPP_APP_SECRET:
        return False
    expected = hmac.new(settings.WHATSAPP_APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.removeprefix("sha256="))


def parse_webhook_payload(payload: dict) -> list[dict]:
    """Flatten Meta's ``entry[].changes[].value`` shape into one dict per message/status, each
    with a stable ``event_id`` for ``InboundEvent`` dedup."""
    events = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            metadata = value.get("metadata") or {}
            if (
                settings.WHATSAPP_PHONE_NUMBER_ID
                and metadata.get("phone_number_id") != settings.WHATSAPP_PHONE_NUMBER_ID
            ):
                continue
            names = {
                contact.get("wa_id"): (contact.get("profile") or {}).get("name")
                for contact in value.get("contacts", [])
            }
            for message in value.get("messages", []):
                if message.get("type") in {"reaction", "system"}:
                    continue
                if not isinstance(message.get("id"), str) or not message["id"]:
                    raise ValueError("Missing WhatsApp message ID.")
                referral = message.get("referral") or {}
                name = names.get(message.get("from"))
                body = (message.get("text") or {}).get("body", "")
                if not isinstance(body, str) or (name is not None and not isinstance(name, str)):
                    raise ValueError("Invalid WhatsApp message.")
                events.append(
                    {
                        "event_id": f"message:{message['id']}",
                        "kind": "message",
                        "from": message.get("from"),
                        "message_id": message.get("id"),
                        "text": body[:4096],
                        "type": message.get("type"),
                        "timestamp": message.get("timestamp"),
                        "account": metadata.get("phone_number_id"),
                    }
                )
                if name:
                    events[-1]["name"] = name[:150]
                if referral:
                    events[-1]["attribution"] = {
                        "referral": referral.get("source_type"),
                        "ad_id": referral.get("source_id"),
                    }
            for status in value.get("statuses", []):
                if (
                    not isinstance(status.get("id"), str)
                    or not status["id"]
                    or not isinstance(status.get("status"), str)
                ):
                    raise ValueError("Invalid WhatsApp delivery status.")
                events.append(
                    {
                        "event_id": f"status:{status['id']}:{status.get('status')}",
                        "kind": "status",
                        "message_id": status.get("id"),
                        "status": status.get("status"),
                        "recipient": status.get("recipient_id"),
                        "timestamp": status.get("timestamp"),
                    }
                )
    return events
