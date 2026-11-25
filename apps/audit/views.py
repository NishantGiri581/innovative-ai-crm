from django.core.paginator import Paginator
from django.shortcuts import render

from apps.accounts.permissions import owner_required

from .models import AuditEvent


@owner_required
def audit_list(request):
    events = AuditEvent.objects.select_related("branch").all()
    action = request.GET.get("action", "").strip()
    if action:
        events = events.filter(action__startswith=action)
    page = Paginator(events, 50).get_page(request.GET.get("page"))
    actions = AuditEvent.objects.order_by("action").values_list("action", flat=True).distinct()
    return render(request, "audit/audit_list.html", {"page": page, "action": action, "actions": actions})
