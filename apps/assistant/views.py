from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_GET

from . import rules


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
        {"questions": questions, "result": result, "key": key, "text": text, "not_understood": not_understood},
    )
