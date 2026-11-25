"""Database-backed login throttling.

Stored in PostgreSQL so it works across all Gunicorn workers without an extra
cache service. Counts failures in a sliding window per username and per IP.
"""

from __future__ import annotations

import ipaddress
from datetime import timedelta

from django.conf import settings
from django.utils import timezone


def client_ip(request) -> str | None:
    """Best-effort client IP.

    X-Forwarded-For is only trusted when the app runs behind the bundled Caddy
    proxy (``CRM_TRUST_X_FORWARDED_FOR``). Caddy appends the real peer address,
    so the right-most entry is the one it set.
    """
    candidate = None
    if settings.CRM_TRUST_X_FORWARDED_FOR:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            candidate = forwarded.split(",")[-1].strip()
    if not candidate:
        candidate = request.META.get("REMOTE_ADDR")
    try:
        return str(ipaddress.ip_address(candidate)) if candidate else None
    except ValueError:
        return None


def normalize_username(username: str) -> str:
    return (username or "").strip().lower()[:150]


def _window_start():
    return timezone.now() - timedelta(seconds=settings.CRM_LOGIN_LOCKOUT_SECONDS)


def is_locked(username: str, ip: str | None, *, pending: int = 0) -> bool:
    """True when failures in the window reach the limit.

    ``pending`` is the number of rows already inserted for the attempt being checked
    (see ``begin_attempt``); they are not counted against the limit.
    """
    from .models import LoginAttempt

    since = _window_start()
    username = normalize_username(username)
    if username:
        user_failures = LoginAttempt.objects.filter(username=username, created_at__gte=since).count() - pending
        if user_failures >= settings.CRM_LOGIN_MAX_FAILURES_PER_USERNAME:
            return True
    if ip:
        ip_failures = LoginAttempt.objects.filter(ip_address=ip, created_at__gte=since).count() - pending
        if ip_failures >= settings.CRM_LOGIN_MAX_FAILURES_PER_IP:
            return True
    return False


def begin_attempt(username: str, ip: str | None):
    """Record the attempt *before* checking the password.

    Each concurrent request inserts its row first and then counts, so the n-th
    simultaneous attempt sees at least n rows: at most the configured number of
    passwords can be checked per window even under parallel requests. The row is
    kept as the failure record, or removed on success / when the attempt is refused.
    """
    from .models import LoginAttempt

    return LoginAttempt.objects.create(username=normalize_username(username), ip_address=ip)


def register_failure(username: str, ip: str | None) -> None:
    from .models import LoginAttempt

    LoginAttempt.objects.create(username=normalize_username(username), ip_address=ip)


def register_success(username: str) -> None:
    from .models import LoginAttempt

    LoginAttempt.objects.filter(username=normalize_username(username)).delete()


def purge_old_attempts(days: int = 1) -> int:
    from .models import LoginAttempt

    deleted, _ = LoginAttempt.objects.filter(created_at__lt=timezone.now() - timedelta(days=days)).delete()
    return deleted
