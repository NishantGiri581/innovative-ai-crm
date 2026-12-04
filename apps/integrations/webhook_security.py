"""Request limits for existing signed local endpoints."""

import hashlib

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone

from apps.accounts.throttle import client_ip

from .models import WebhookWindow


def check_request(request, route, *, body_limit):
    try:
        length = int(request.META.get("CONTENT_LENGTH") or "0")
    except ValueError:
        return HttpResponse(status=400)
    if length < 0:
        return HttpResponse(status=400)
    if length > body_limit:
        return HttpResponse(status=413)

    now = timezone.now()
    minute = now.replace(second=0, microsecond=0)
    key = hashlib.sha256((client_ip(request) or "unknown").encode()).hexdigest()
    with transaction.atomic():
        bucket, _ = WebhookWindow.objects.select_for_update().get_or_create(route=route, client_key=key, window=minute)
        if bucket.count >= max(1, settings.CRM_WEBHOOK_REQUESTS_PER_MINUTE):
            return HttpResponse(status=429, headers={"Retry-After": str(60 - now.second)})
        bucket.count += 1
        bucket.save(update_fields=["count"])
    return None
