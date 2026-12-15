from .branding import BRAND


def branding(request):
    """Expose shared brand identity to every server-rendered page."""
    return {"brand": BRAND}
