"""Email — Django's own SMTP backend (``django.core.mail``), not a new dependency.

Sends a quotation (and, soon, booking confirmations) with the PDF generated fresh from the lead's
current data at send time (``apps.integrations.pdf``), so the outbox never stores a stale copy or
duplicates the binary. Needs ``EMAIL_HOST``/``EMAIL_HOST_USER``/``EMAIL_HOST_PASSWORD``; without
them ``send`` raises ``NotConfigured``.
"""

from __future__ import annotations

from email.utils import make_msgid

from django.conf import settings
from django.core.mail import EmailMessage

from ..adapters import NotConfigured
from ..models import OutboundTask


def _require_config():
    if not (settings.EMAIL_HOST and settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD):
        raise NotConfigured(
            "Email is not configured: set EMAIL_HOST, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD "
            "(and DEFAULT_FROM_EMAIL) — see docs/installation.md."
        )


def send(task: OutboundTask) -> str:
    """``task.payload`` is ``{"to": [...], "subject": ..., "body": ..., "lead_id": <optional>}``.
    When ``lead_id`` is present the current quotation PDF for that lead is attached."""
    _require_config()
    payload = task.payload
    to = payload.get("to") or []
    if not to:
        raise ValueError("Email task payload is missing 'to'.")

    message_id = make_msgid()
    message = EmailMessage(
        subject=payload.get("subject", ""),
        body=payload.get("body", ""),
        from_email=settings.DEFAULT_FROM_EMAIL or settings.EMAIL_HOST_USER,
        to=to,
        headers={"Message-ID": message_id},
    )
    lead_id = payload.get("lead_id")
    if lead_id:
        from apps.leads.models import Lead

        from ..pdf import render_quotation_pdf

        lead = Lead.objects.select_related("customer", "assigned_to").filter(pk=lead_id).first()
        if lead is not None:
            message.attach(f"quotation-{lead.pk}.pdf", render_quotation_pdf(lead), "application/pdf")
    message.send()
    return message_id
