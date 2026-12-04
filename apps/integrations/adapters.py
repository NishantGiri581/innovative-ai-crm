"""Provider adapters: one function per provider that actually sends an ``OutboundTask``.

Providers are added only when their credentials and any required approval are available; missing
configuration leaves queued tasks in ``needs_attention`` instead of repeatedly attempting delivery.

To add a provider: write an adapter returning the provider reference id or a tuple of reference id
and result data (for ``task.mark_sent``), raising on failure (retryable errors are recorded via
``task.mark_failed``; uncertain external side effects require ``NeedsAttention``), then register
it in ``ADAPTERS`` below. Read credentials from environment variables (see docs/installation.md) —
never hard-code or store them in the database.
"""

from __future__ import annotations

from collections.abc import Callable

from .models import OutboundTask


class NotConfigured(Exception):
    """Raised by an adapter whose credentials aren't set — handled the same as no adapter at all
    (the task lands as needs_attention, no retry backoff wasted on a problem retrying can't fix)."""


class NeedsAttention(Exception):
    """A provider may have accepted a request; require human reconciliation before any retry."""


class RetryableInboundError(Exception):
    """A read-only provider lookup can safely be retried."""


def _whatsapp_send(task: OutboundTask) -> str:
    from .providers import whatsapp

    return whatsapp.send(task)


def _email_send(task: OutboundTask) -> str:
    from .providers import email

    return email.send(task)


def _google_calendar_send(task: OutboundTask) -> str:
    from .providers import google_calendar

    return google_calendar.send(task)


def _razorpay_send(task: OutboundTask):
    from .providers import razorpay

    return razorpay.create_payment_link(task)


def _tally_prepare(task):
    from .providers import tally

    return tally.prepare(task)


def _zoho_books_send(task):
    from .providers import zoho_books

    return zoho_books.send(task)


ADAPTERS: dict[str, Callable] = {
    "whatsapp": _whatsapp_send,
    "email": _email_send,
    "google_calendar": _google_calendar_send,
    "razorpay": _razorpay_send,
    "tally": _tally_prepare,
    "zoho_books": _zoho_books_send,
}
