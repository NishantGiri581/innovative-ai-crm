"""Helpers for writing audit events.

Call ``record_event`` inside the same ``transaction.atomic()`` block as the
change it describes, so the change and its audit row commit or roll back
together.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from django.db import models

from apps.accounts.throttle import client_ip

from .models import AuditEvent

_SENSITIVE_KEYS = {"password", "password1", "password2", "new_password1", "new_password2", "token", "secret"}


def _jsonable(value):
    if isinstance(value, models.Model):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime, Decimal)):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return value


def model_changes(before: dict, instance, fields) -> dict:
    """Return {field: [old, new]} for fields whose value changed."""
    changes = {}
    for field in fields:
        old = before.get(field)
        new = getattr(instance, field)
        if old != new:
            changes[field] = [_jsonable(old), _jsonable(new)]
    return changes


def record_event(request, action: str, *, target=None, branch=None, changes=None, actor=None) -> AuditEvent:
    actor = actor if actor is not None else getattr(request, "user", None)
    if actor is not None and not actor.is_authenticated:
        actor = None
    clean_changes = {k: v for k, v in (changes or {}).items() if k.lower() not in _SENSITIVE_KEYS}
    return AuditEvent.objects.create(
        actor=actor,
        actor_label=actor.get_username() if actor else "",
        action=action,
        target_type=target._meta.label_lower if target is not None else "",
        target_id=str(target.pk) if target is not None else "",
        target_label=str(target)[:200] if target is not None else "",
        branch=branch,
        changes=clean_changes,
        ip_address=client_ip(request) if request is not None else None,
    )
