import hashlib

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.audit.services import record_event

from . import local_ai, rules


@login_required
@require_GET
def home(request):
    """Read-only. GET only; answers are computed from permission-scoped queries."""
    key = request.GET.get("q", "")
    text = request.GET.get("ask", "").strip()[:200]
    not_understood = False
    if text and not key:
        key = rules.match(text) or ""
        not_understood = not key
    result = rules.answer(request.user, key) if key else None
    questions = [(k, label) for k, label, _fn, _w in rules.QUESTIONS]
    return render(
        request,
        "assistant/home.html",
        {
            "questions": questions,
            "result": result,
            "key": key,
            "text": text,
            "not_understood": not_understood,
            "local_model_enabled": local_ai.enabled(),
        },
    )


@never_cache
@login_required
@require_POST
def local_draft(request):
    if not local_ai.enabled():
        raise Http404
    salt = "assistant.local-draft"
    token = request.POST.get("review", "")
    if token:
        try:
            proposal = signing.loads(token, salt=salt, max_age=900)
        except signing.BadSignature:
            return HttpResponseBadRequest("This draft review has expired.")
        if proposal["user"] != request.user.pk or not rules.answer(request.user, proposal["key"]):
            raise Http404
        record_event(
            request,
            "assistant.draft_reviewed",
            changes={"question": proposal["key"], "digest": hashlib.sha256(proposal["text"].encode()).hexdigest()},
        )
        return render(request, "assistant/draft.html", {"draft": proposal["text"], "reviewed": True})
    key = request.POST.get("key", "")
    result = rules.answer(request.user, key)
    if not result:
        raise Http404
    try:
        text = local_ai.draft(key, result.count, len(result.rows))
    except local_ai.LocalModelUnavailable:
        return render(request, "assistant/draft.html", {"unavailable": True}, status=503)
    return render(
        request,
        "assistant/draft.html",
        {
            "draft": text,
            "token": signing.dumps({"user": request.user.pk, "key": key, "text": text}, salt=salt),
        },
    )
