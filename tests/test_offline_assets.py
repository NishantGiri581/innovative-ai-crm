"""The CRM must run with the internet disconnected: no external assets or calls.

Phase 11 added `apps.integrations` at the user's explicit request for a *hybrid* model: the CRM
itself (every app below) still runs fully offline, but configured integration providers reach out
once a connection is available, strictly from the files in ``NETWORK_ALLOWED`` below — nothing
else. Adding a file to that list is a deliberate, reviewed decision, not something to do to silence
this test; see docs/architecture.md → "Integrations"."""

import re
from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
EXTERNAL_REF = re.compile(
    r"""(?:src|href|action)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//|@import\s+["']?(?:https?:)?//""",
    re.I,
)
NETWORK_MODULES = re.compile(
    # Import statements only (not e.g. a settings string like "django.core.mail.backends.smtp.…",
    # which configures which backend to use but doesn't itself make a call).
    r"^\s*(?:import|from)\s+(requests|httpx|urllib3|aiohttp|openai|anthropic|smtplib|http\.client|django\.core\.mail)\b"
    r"|urllib\.request",
    re.M,
)
NETWORK_ALLOWED = {
    # One file per integration provider, each calling exactly one documented, fixed-host API (or,
    # for email, the configured SMTP server) over an encrypted connection, and run only via the one
    # systemd unit (innovative-crm-outbox.service) with outbound internet enabled — see
    # docs/architecture.md → "Integrations".
    "apps/integrations/providers/whatsapp.py",
    "apps/integrations/providers/email.py",
    "apps/integrations/providers/facebook_leads.py",
    "apps/integrations/providers/google_calendar.py",
    "apps/integrations/providers/razorpay.py",
    "apps/integrations/providers/zoho_books.py",
    # Optional fixed-loopback-only Ollama connection. The web service still denies internet access.
    "apps/assistant/local_ai.py",
}


def _files(*patterns):
    for pattern in patterns:
        for path in ROOT.glob(pattern):
            if ".venv" not in path.parts and "staticfiles" not in path.parts:
                yield path


def test_templates_and_static_have_no_external_assets():
    offenders = [
        str(p.relative_to(ROOT))
        for p in _files("templates/**/*.html", "apps/**/templates/**/*.html", "static/**/*.css", "static/**/*.js")
        if EXTERNAL_REF.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_application_code_makes_no_network_calls():
    offenders = [
        str(p.relative_to(ROOT))
        for p in _files("apps/**/*.py", "config/**/*.py")
        if "tests" not in p.parts
        and p.relative_to(ROOT).as_posix() not in NETWORK_ALLOWED
        and NETWORK_MODULES.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_network_allowlist_has_no_stale_or_missing_entries():
    """Keeps NETWORK_ALLOWED honest: every entry must still exist and still be the reason it's
    listed (use a network module) — a later refactor that removes the call must also remove it here."""
    for rel in NETWORK_ALLOWED:
        path = ROOT / rel
        assert path.is_file(), f"{rel} is in NETWORK_ALLOWED but no longer exists"
        assert NETWORK_MODULES.search(path.read_text(encoding="utf-8")), (
            f"{rel} is in NETWORK_ALLOWED but no longer references a network module — remove it"
        )
