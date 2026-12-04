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
from django.utils import timezone

from ..adapters import NeedsAttention, NotConfigured
from ..models import OutboundTask


def _require_config():
    if not (settings.EMAIL_HOST and settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD):
        raise NotConfigured(
            "Email is not configured: set EMAIL_HOST, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD "
            "(and DEFAULT_FROM_EMAIL) — see docs/installation.md."
        )


def send(task: OutboundTask) -> str:
    """Send an email task, attaching only its explicitly selected deliverable quotation."""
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
        from apps.travel.models import Quotation

        from ..pdf import render_quotation_pdf

        lead = Lead.objects.select_related("customer", "assigned_to").filter(pk=lead_id).first()
        if lead is None:
            raise ValueError("Quotation email task references a missing enquiry.")
        quotation_id = payload.get("quotation_id")
        if not quotation_id:
            raise ValueError("Quotation email task is missing its selected version.")
        quotation = Quotation.objects.filter(pk=quotation_id, lead=lead).first()
        if quotation is None:
            raise ValueError("Quotation email task references a missing version.")
        if quotation.status not in {Quotation.Status.SHARED, Quotation.Status.ACCEPTED}:
            raise ValueError("Only a shared or accepted quotation can be emailed.")
        if quotation.status == Quotation.Status.SHARED and quotation.valid_until < timezone.localdate():
            raise ValueError("The selected quotation has expired.")
        if payload.get("quotation_version") != quotation.version:
            raise ValueError("Quotation email task version does not match the selected record.")
        message.attach(
            f"quotation-{lead.pk}-v{quotation.version}.pdf",
            render_quotation_pdf(lead, quotation),
            "application/pdf",
        )
    sent = message.send()
    if task.kind == "inbox_reply" and sent != 1:
        raise NeedsAttention("SMTP did not confirm the reply. Check delivery before replying again.")
    return message_id
