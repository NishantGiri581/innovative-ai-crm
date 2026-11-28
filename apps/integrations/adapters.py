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

ADAPTERS: dict[str, Callable[[OutboundTask], str]] = {}


class NotConfigured(Exception):
    """Raised by process_outbox itself for a provider with no adapter registered."""
