from .models import Business


def business(request):
    """Expose the business name to every template (one cheap PK lookup)."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"current_business": Business.current()}
