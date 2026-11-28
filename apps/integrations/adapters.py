"""Provider adapters: one function per provider that actually sends an ``OutboundTask``.

None are implemented yet — every provider in ``apps.integrations.models.Provider`` needs its own
account, credentials and approval (WhatsApp Business verification, a Razorpay merchant account,
a Zoho/Tally connection, ...) that only the business owner can provision. Until one is wired in
here, its queued tasks sit as ``needs_attention`` with a clear reason instead of being attempted
and silently failing.

To add a provider: write ``def send_<provider>(task: OutboundTask) -> str`` returning the
provider's reference id for the sent item (for ``task.mark_sent``), raising on failure (anything
raised is caught by ``process_outbox`` and recorded via ``task.mark_failed``), then add it to
``ADAPTERS`` below. Read credentials from environment variables (see docs/installation.md) —
never hard-code or store them in the database.
"""

from __future__ import annotations

from collections.abc import Callable

from .models import OutboundTask


class NotConfigured(Exception):
    """Raised by an adapter whose credentials aren't set — handled the same as no adapter at all
    (the task lands as needs_attention, no retry backoff wasted on a problem retrying can't fix)."""


def _whatsapp_send(task: OutboundTask) -> str:
    from .providers import whatsapp

    return whatsapp.send(task)


def _email_send(task: OutboundTask) -> str:
    from .providers import email

    return email.send(task)


def _google_calendar_send(task: OutboundTask) -> str:
    from .providers import google_calendar

    return google_calendar.send(task)


ADAPTERS: dict[str, Callable[[OutboundTask], str]] = {
    "whatsapp": _whatsapp_send,
    "email": _email_send,
    "google_calendar": _google_calendar_send,
}
